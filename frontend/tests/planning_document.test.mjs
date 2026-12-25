// Planning YAML is an editing view: references and disabled constraints survive
// form overlays; numeric bounds must remain decimal strings, never JS floats.
// The Docker logic runner bundles tests as ESM while yaml's Node entry is
// CommonJS and dynamically requires built-in modules. Provide Node's require
// before the deferred import initializes the bundled yaml dependency.
import { createRequire } from 'node:module'
globalThis.require = createRequire(import.meta.url)
const { planningDraftToYaml, planningFromYaml, planningToYaml } = await import('../src/features/config/planningDocument.ts')
const { parseDocument } = await import('yaml')

let failed = 0
function check(name, ok) {
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}`)
  if (!ok) failed += 1
}
const source = `objective:
  sense: minimize
  expression: hp1__upfront_capex
variables:
  hp_cap:
    device_ref: hp1
    parameter: rated_heat_kw
    lower_bound: 50.000000000000000000000000000001
    upper_bound: "999999999999999999999.000001"
    unit: kW
constraints:
  scalar:
    type: scalar_relation
    expression: 1 <= 2
    enabled: true
  heat_gate:
    type: step_relation
    references:
      heat:
        instance: hp1
        interface: heat_out
    expression: heat[t] <= 0.5 * hp_cap
    enabled: true
  disabled_gate:
    type: step_relation
    references:
      heat:
        instance: hp1
        interface: heat_out
    expression: heat[t] <= 0 kW
    enabled: false
  amount_cap:
    type: amount_relation
    references:
      spend:
        kind: amount
        id: additional_spend
        period: {kind: financial_year, year: 2}
      rate:
        kind: amount
        id: annual_rate
        period: {kind: scalar}
    expression: spend <= 1 year * rate
    enabled: true
`
const parsed = planningFromYaml(source)
check('unquoted high-precision decimal retained exactly', parsed.variables.hp_cap.lower_bound === '50.000000000000000000000000000001')
check('quoted high-precision decimal retained exactly', parsed.variables.hp_cap.upper_bound === '999999999999999999999.000001')
check('scalar and step coexist', parsed.constraints.scalar.type === 'scalar_relation' && parsed.constraints.heat_gate.type === 'step_relation')
check('real instance/port ref remains distinct from alias', parsed.constraints.heat_gate.references.heat.instance === 'hp1' && parsed.constraints.heat_gate.references.heat.interface === 'heat_out')
check('disabled step stays present', parsed.constraints.disabled_gate.enabled === false)
check('amount aliases retain their kind, ID and explicit periods', parsed.constraints.amount_cap.references.spend.id === 'additional_spend' && parsed.constraints.amount_cap.references.spend.period.year === 2 && parsed.constraints.amount_cap.references.rate.period.kind === 'scalar')

// Omitted constraints and default enabled semantics
const withoutConstraints = `objective:
  sense: minimize
  expression: hp_cap
variables:
  v1:
    device_ref: hp1
    parameter: rated_heat_kw
`
const parsedWithoutConstraints = planningFromYaml(withoutConstraints)
check('omitted constraints parses without error', parsedWithoutConstraints.constraints === undefined)
check('round-trip without constraints preserved', JSON.stringify(planningFromYaml(planningToYaml(parsedWithoutConstraints))) === JSON.stringify(parsedWithoutConstraints))

const omittedEnabledYaml = `objective:
  sense: minimize
  expression: hp_cap
variables:
  v1:
    device_ref: hp1
    parameter: rated_heat_kw
constraints:
  c_omitted:
    type: scalar_relation
    expression: 1 <= 2
  c_disabled:
    type: scalar_relation
    expression: 1 <= 3
    enabled: false
`
const parsedOmittedEnabled = planningFromYaml(omittedEnabledYaml)
check('omitted enabled parses as undefined', parsedOmittedEnabled.constraints.c_omitted.enabled === undefined)
check('explicit enabled: false parses as false', parsedOmittedEnabled.constraints.c_disabled.enabled === false)

const restored = planningFromYaml(planningToYaml(parsed))
check('YAML round-trip preserves full body', JSON.stringify(restored) === JSON.stringify(parsed))
check('other form fields can change without dropping references', (() => {
  const modified = { ...parsed, objective: { ...parsed.objective, expression: 'hp1__upfront_capex + 0 CNY' } }
  const read = planningFromYaml(planningToYaml(modified))
  return read.constraints.heat_gate.references.heat.interface === 'heat_out' && !read.constraints.disabled_gate.enabled
})())

const variableRows = [
  ['variable_2', { ...parsed.variables.hp_cap }],
  ['', { device_ref: '', parameter: '', lower_bound: null, upper_bound: null, unit: null }],
  ['hp_cap', { ...parsed.variables.hp_cap, lower_bound: '11' }],
  ['hp_cap_5', { ...parsed.variables.hp_cap, lower_bound: '22' }],
  ['hp_cap', { ...parsed.variables.hp_cap, lower_bound: '33' }],
  ['', { ...parsed.variables.hp_cap, lower_bound: '44' }],
]
const constraintRows = [
  ['constraint_2', parsed.constraints.heat_gate],
  ['', { type: '', expression: '', enabled: true }],
  ['gate', parsed.constraints.heat_gate],
  ['gate_5', parsed.constraints.scalar],
  ['gate', parsed.constraints.disabled_gate],
]
const draftText = planningDraftToYaml(parsed, variableRows, constraintRows)
// Inspect rows directly: a JSON object cannot represent duplicate draft names.
const draftAst = parseDocument(draftText, { uniqueKeys: false })
const draftVariables = draftAst.get('variables', true).items
const draftConstraints = draftAst.get('constraints', true).items
check('draft preserves all variable names and row order', JSON.stringify(draftVariables.map(p => p.key.value)) === JSON.stringify(variableRows.map(([name]) => name)))
check('draft retains precise bounds in every variable row', JSON.stringify(draftVariables.map(p => p.value.get('lower_bound'))) === JSON.stringify(variableRows.map(([, value]) => value.lower_bound)))
check('draft preserves all constraint names and row order', JSON.stringify(draftConstraints.map(p => p.key.value)) === JSON.stringify(constraintRows.map(([name]) => name)))
check('draft retains every constraint expression', JSON.stringify(draftConstraints.map(p => p.value.get('expression'))) === JSON.stringify(constraintRows.map(([, value]) => value.expression)))
check('draft retains disabled state and real references', draftConstraints[4].value.get('enabled') === false && draftConstraints[4].value.getIn(['references', 'heat', 'instance']) === 'hp1')
let duplicateDraftRejected = false
try { planningFromYaml(draftText) } catch { duplicateDraftRejected = true }
check('duplicate draft rows remain rejected at save parsing', duplicateDraftRejected)

const completeDraft = planningDraftToYaml(parsed, Object.entries(parsed.variables), Object.entries(parsed.constraints))
check('complete form draft preserves the existing planning body', JSON.stringify(planningFromYaml(completeDraft)) === JSON.stringify(parsed))
for (const [name, invalid] of [
  ['broken YAML', source + '\ninvalid: ['],
  ['duplicate keys', source.replace('  heat_gate:', '  scalar:\n    type: scalar_relation\n    expression: 1 <= 2\n  heat_gate:')],
]) {
  let rejected = false
  try { planningFromYaml(invalid) } catch { rejected = true }
  check(name + ' rejected without fallback', rejected)
}
const ux = await import('../src/features/config/planningUx.ts')
const { formatDiagnosticFieldLabel } = await import('../src/components/DiagnosticsList.tsx')
const devices = [
  { ref: 'bat', asset_origin: 'new', economics: { construction: [{ id: 'equipment' }], maintenance: [{ id: 'om' }] } },
  { ref: 'grid', asset_origin: 'existing', economics: { energy_tariffs: {
    buy: { direction: 'purchase', max_capacity_charge: { rate: {} } },
    sell: { direction: 'sale' },
  } } },
]
const cost = ux.buildObjectivePresetExpression('total_cost', devices)
check('cost terms use configured directions, including negative sales with +',
  cost.sense === 'minimize' && cost.expression ===
    'bat__construction + bat__maintenance + grid__buy__energy_purchase + grid__buy__max_capacity_charge + grid__sell__energy_sale')
check('only the exact unordered set is restored as total cost',
  ux.detectObjectivePreset('minimize', cost.expression.split(' + ').reverse().join('+'), devices) === 'total_cost')
for (const expr of ['bat__maintenance', '2 * bat__construction', '(bat__construction)', cost.expression + ' + bat__maintenance']) {
  check('custom expression kept: ' + expr, ux.detectObjectivePreset('minimize', expr, devices) === 'custom')
}
check('no construction on canvas disables initial CAPEX', ux.buildObjectivePresetExpression('initial_capex', devices.slice(1)) === null)
check('allocation skips occupied IDs', ux.allocateUniqueKey('var_', ['var_2', 'pv_cap', 'var_1']) === 'var_3')
check('dimensionless and composite constants',
  ux.formatQuantityToken('10', '1') === '10' && ux.formatQuantityToken('10', 'm³/h') === '10 m³/h')
for (const kind of ['capex_limit', 'purchase_limit', 'scale_sum', 'scale_ratio', 'custom_scalar']) {
  check(`scalar constraint backend type for ${kind}`, ux.constraintBackendType(kind) === 'scalar_relation')
}
check('detectConstraintUi recognizes scalar_relation capex_limit',
  ux.detectConstraintUi('scalar_relation', 'bat__construction <= 1000 CNY', undefined, new Set(['pv_cap']), 'CNY').uiKind === 'capex_limit')
check('detectConstraintUi recognizes scalar_relation purchase_limit',
  ux.detectConstraintUi('scalar_relation', 'grid__buy__energy_purchase <= 500 CNY', undefined, new Set(['pv_cap']), 'CNY').uiKind === 'purchase_limit')
check('detectConstraintUi recognizes scalar_relation scale_ratio',
  ux.detectConstraintUi('scalar_relation', 'pv_cap >= 2 * bat_cap', undefined, new Set(['pv_cap', 'bat_cap']), 'CNY').uiKind === 'scale_ratio')
const context = {
  planningVariables: [{ name: 'var_9' }, { name: 'pv_cap' }],
  planningConstraints: ['scale_sum', 'capex_limit', 'scale_sum'].map((group, i) => ({
    name: 'legacy_' + i, group, label: ux.constraintUiLabel(group, true),
  })),
  devicesById: { bat: { construction: [{ id: 'equipment' }], maintenance: [
    { kind: 'annual_constant', id: 'routine' }, { kind: 'interface_flow', id: 'load' },
    { kind: 'annual_constant', id: 'inspection' },
  ], equations: { relations: [{ id: 'capacity' }, { id: 'balance' }] } } },
}
for (const [path, locale, label] of [
  ['planning.variables.pv_cap.unit', 'en-US', 'Optimization Scale #2'],
  ['planning.constraints.legacy_2.expression', 'zh', '合计装机限额 #2'],
  ['devices.bat.economics.construction.equipment', 'en', 'Construction Cost #1'],
  ['economics.maintenance[1].interface', 'zh', '按流量变动维护 #1'],
  ['economics.maintenance.inspection', 'zh', '年度固定维护 #2'],
  ['equations.relations.balance', 'zh', '技术方程 #2'],
  ['planning.constraints.removed', 'zh', '规划约束 #removed'],
]) check(path, formatDiagnosticFieldLabel(path, 'bat', context, locale) === label)

// Nullable sizing properties remain selectable in scalarNumericProperties when they have unit or numeric valid_range
const nullCapDevice = {
  ref: 'pv1',
  name: 'pv1',
  display_name: 'PV 1',
  asset_origin: 'new',
  properties: {
    rated_capacity_kwp: { value: null, unit: 'kWp', valid_range: { minimum: 0, maximum: null } },
    null_unit_only: { value: null, unit: 'kW' },
    null_range_only: { value: null, valid_range: { minimum: 0, maximum: 100 } },
    null_untyped: { value: null, unit: '' },
    cop: { value: 3.2, unit: '1' },
    str_num: { value: '150', unit: 'kW' },
    flag: { value: true, unit: '1' },
    label: { value: 'abc', unit: '1' },
  },
  interfaces: {},
  equations: { variables: {}, relations: [] },
  predefined_interfaces: {},
}
const selectableKeys = ux.scalarNumericProperties(nullCapDevice).map(([k]) => k)
check(
  'scalarNumericProperties retains null properties with unit or numeric valid_range and excludes untyped null/bool/text',
  JSON.stringify(selectableKeys) === JSON.stringify(['rated_capacity_kwp', 'null_unit_only', 'null_range_only', 'cop', 'str_num']),
)

if (failed) process.exitCode = 1
