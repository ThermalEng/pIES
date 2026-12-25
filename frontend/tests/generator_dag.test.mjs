import assert from 'node:assert/strict'
import {
  buildDefaultGeneratorParameters, collectSelectableColumns, deriveStaticOutputPreview,
  extractRecipeReferencedDatasetIds, findDescendantDatasetIds, readDataReferenceConstraint,
  driverUnitDims, factorUnitCompatible, suggestFormulaAlias, unitsCompatible,
  validateDailySchedulePeriods, validateEqualLengthInputs, validateFormulaExpression,
  validateGeneratorParameterSemantics, validatePeriodMultipleOfSource,
} from '../src/features/datasets/generatorDag.ts'

assert.deepEqual(driverUnitDims('MW', 'integrate_step'), { energy: 1 })
assert.deepEqual(driverUnitDims('m³/h', 'integrate_step'), { volume: 1 })
assert.deepEqual(driverUnitDims('kW', 'sum_step'), { power: 1 })
assert.equal(unitsCompatible('kgCO₂/kWh', ['tCO2/MWh']), true)
assert.equal(unitsCompatible('%', ['1']), true)
assert.equal(unitsCompatible('元/kWh', ['USD/MWh']), false)
for (const [port, aggregation, factor, product, expected] of [
  ['kW', 'integrate_step', 'kgCO2/kWh', 'tCO2', true],
  ['m³/h', 'integrate_step', 'kgCO2/m³', 'kgCO2', true],
  ['kWh', 'sum_step', 'm³/MWh', 'm³', true],
  ['kWh', 'integrate_step', 'm³/MWh', 'm³', false],
  ['kg/h', 'integrate_step', 'GJ/kg', 'MWh', true],
  ['MW', 'integrate_step', 'CNY/MWh', 'USD', false],
  ['MW', 'integrate_step', 'USD/MWh', 'USD', true],
]) {
  assert.equal(factorUnitCompatible(port, aggregation, factor, product), expected, [port, factor, product].join(' '))
}

const column = { name: 'load', unit: 'kW' }
const source = { dataset_id: 1, column: 'load' }
const declared_output = { resolution: '15min', schema: 'ies.device-data', source_mode: 'data_full', columns: [column] }
const recipe = {
  parameters: { inputs: [{ source }, { source }], ignored: { ...source, dataset_id: 9 } },
  reference_paths: ['inputs.0.source', 'inputs.1.source'],
}
assert.deepEqual(extractRecipeReferencedDatasetIds(recipe), [1])
const datasets = [
  { id: 1, name: 'load', generator_recipe: { declared_output } },
  { id: 2, generator_recipe: recipe },
  { id: 3, generator_recipe: { parameters: { source: { ...source, dataset_id: 2 } } } },
  { id: 4, status: 'deprecated', generator_recipe: recipe },
]
assert.deepEqual(findDescendantDatasetIds(datasets, 1), new Set([1, 2, 3]))
assert.deepEqual(findDescendantDatasetIds(datasets, null), new Set())
const options = collectSelectableColumns(datasets, {}, new Set())
assert.equal(options.length, 1)
assert.equal(options[0].resolution, '15min')
const latest = { resolution: '1h', units: { load: 'kW' }, quality_report: { row_count: 8760 } }
const legacy = { id: 8, generator_recipe: { declared_output: { ...declared_output, resolution: null } } }
const selectable = collectSelectableColumns(
  [datasets[0], legacy, { id: 9 }, { id: 10 }],
  { 1: latest, 8: latest, 9: { ...latest, resolution: '30min', quality_report: { row_count: 17520 } }, 10: { units: latest.units } },
  new Set(),
)
assert.deepEqual(selectable.map(o => [o.datasetId, o.resolution, o.rowCount]),
  [[1, '15min', 8760], [8, '1h', 8760], [9, '30min', 17520], [10, null, null]])
assert.equal(options[0].hasVersions, false)
assert.equal(options[0].rowCount, null)
assert.equal(options[0].column, 'load')
assert.deepEqual(collectSelectableColumns(datasets, {}, new Set([1])), [])
const plugin = { output_contract: { kind: 'from_references', source_param: 'source', source_mode: { from_param: 'mode' } } }
assert.deepEqual(deriveStaticOutputPreview(plugin, { source, mode: 'data_full' }, options),
  { schema: 'ies.device-data', sourceMode: 'data_full', columns: [column] })
const ref = { data_reference: { kind: 'dataset_column', allowed_modes: ['data_full'], unit_compatible_with: 'kWh' } }
assert.deepEqual(buildDefaultGeneratorParameters({ properties: { source: ref, scale: { default: 0 } } }),
  { source: { dataset_id: '', column: '' }, scale: 0 })
const price = { id: 5, generator_recipe: { declared_output: {
  schema: 'ies.device-data', source_mode: 'data_full', columns: [{ name: 'price', unit: 'CNY/kWh' }],
} } }
const mixed = { allowedModes: ['data_full'], unitCompatibleWith: [] }
assert.deepEqual({
  energy: collectSelectableColumns(datasets, {}, new Set(), readDataReferenceConstraint(ref)).map(o => o.column),
  mixed: collectSelectableColumns([price], {}, new Set(), mixed).map(o => o.column),
}, { energy: [], mixed: ['price'] })

// output_contract.columns[].unit supports {from_param: "<param>"} (PR11 B3)
const touPlugin = {
  parameters_schema: { properties: { unit: { default: 'CNY/kWh' } } },
  output_contract: {
    schema: 'ies.device-data',
    source_mode: 'data_full',
    kind: 'fixed_columns',
    columns: [{ name: 'price', unit: { from_param: 'unit' } }],
  },
}
assert.deepEqual(
  deriveStaticOutputPreview(touPlugin, { unit: 'USD/kWh' }, []),
  { schema: 'ies.device-data', sourceMode: 'data_full', columns: [{ name: 'price', unit: 'USD/kWh' }] },
)

// Direct items.data_reference and seasonal_joint's nested source share the same upstream.
const direct = { type: 'object', data_reference: { kind: 'dataset_column' } }
const nested = { type: 'object', properties: { source: direct } }
for (const [items, expected] of [[direct, { dataset_id: '', column: '' }], [nested, { source: { dataset_id: '', column: '' } }]]) {
  const schema = { properties: { inputs: { type: 'array', items } } }
  assert.deepEqual(buildDefaultGeneratorParameters(schema), { inputs: [expected] })
}
assert.deepEqual(deriveStaticOutputPreview(plugin, { source: [source], mode: 'data_full' }, options).columns, [column])
assert.deepEqual(deriveStaticOutputPreview(plugin, {
  source: [{ source, output_column: 'renamed' }], mode: 'data_full',
}, options).columns, [{ name: 'renamed', unit: 'kW' }])

// Same physical dimensions as backend iesplan.core.units.units_compatible.
const quantities = [{ id: 6, generator_recipe: { declared_output: {
  ...declared_output, columns: [{ name: 'heat', unit: 'kWh' }, { name: 'mass', unit: 'kg' }],
} } }]
function compatibleColumns(unit) {
  const constraint = readDataReferenceConstraint({ data_reference: {
    kind: 'dataset_column', unit_compatible_with: unit,
  } })
  return collectSelectableColumns(quantities, {}, new Set(), constraint).map(o => o.column)
}
assert.deepEqual([compatibleColumns('MJ'), compatibleColumns('kcal'), compatibleColumns('t')],
  [['heat'], ['heat'], ['mass']])

// Match the same data_reference cases as backend/tests/test_data_generator_dag.py.
for (const [unit, expected] of [['kg/h', 't/s'], ['元/MWh', 'CNY/kWh'], ['kW/kW', '%']]) {
  const series = { id: 7, generator_recipe: { declared_output: {
    ...declared_output, columns: [{ name: 'value', unit }],
  } } }
  const constraint = readDataReferenceConstraint({ data_reference: {
    kind: 'dataset_column', unit_compatible_with: expected,
  } })
  assert.deepEqual(collectSelectableColumns([series], {}, new Set(), constraint).map(o => o.column),
    ['value'], unit + ' compatible with ' + expected)
}

// buildDefaultGeneratorParameters clones array-of-objects defaults so edits never mutate schema.
const scheduleSchema = {
  properties: {
    periods: {
      type: 'array',
      daily_schedule: {
        granularity_minutes: 30,
        require_exact_coverage: true,
        reject_sub_resolution_boundaries: true,
      },
      default: [
        { label: '谷段', start: '22:00', end: '07:00', price: 0.32 },
        { label: '日间', start: '07:00', end: '22:00', price: 0.85 },
      ],
    },
  },
}
const clonedDefaults = buildDefaultGeneratorParameters(scheduleSchema)
assert.deepEqual(clonedDefaults.periods, scheduleSchema.properties.periods.default)
assert.notEqual(clonedDefaults.periods, scheduleSchema.properties.periods.default)
assert.notEqual(clonedDefaults.periods[0], scheduleSchema.properties.periods.default[0])
clonedDefaults.periods[0].price = -0.2
assert.equal(scheduleSchema.properties.periods.default[0].price, 0.32)

// validateDailySchedulePeriods: wrap-around, negative price, gap, overlap, 1h :30 rejection
assert.deepEqual(
  validateDailySchedulePeriods(clonedDefaults.periods, '1h', 'zh'),
  { ok: true, coveredSlots: 48, error: null },
)
const halfHourSchedule = [
  { label: '深谷', start: '23:30', end: '06:30', price: -0.15 },
  { label: '日间', start: '06:30', end: '23:30', price: 0.75 },
]
assert.equal(validateDailySchedulePeriods(halfHourSchedule, '30min', 'en').ok, true)
assert.equal(validateDailySchedulePeriods(halfHourSchedule, '15min', 'en').ok, true)
const res1h = validateDailySchedulePeriods(halfHourSchedule, '1h', 'zh')
assert.equal(res1h.ok, false)
assert.match(res1h.error ?? '', /:30/)

const gapCheck = validateDailySchedulePeriods(
  [{ start: '00:00', end: '08:00', price: 0.3 }, { start: '10:00', end: '24:00', price: 0.8 }],
  '1h',
  'en',
)
assert.equal(gapCheck.ok, false)
assert.equal(gapCheck.coveredSlots, 44)
assert.match(gapCheck.error ?? '', /08:00-10:00/)

const overlapCheck = validateDailySchedulePeriods(
  [{ start: '00:00', end: '14:00', price: 0.5 }, { start: '12:00', end: '24:00', price: 0.9 }],
  '1h',
  'en',
)
assert.equal(overlapCheck.ok, false)
assert.match(overlapCheck.error ?? '', /12:00-14:00/)

assert.equal(
  validateDailySchedulePeriods([{ start: '09:00', end: '09:00', price: 0.5 }], '1h', 'en').ok,
  false,
)
assert.equal(
  validateDailySchedulePeriods([{ start: '09:00', end: '00:00', price: 0.5 }], '1h', 'en').ok,
  false,
)

// validatePeriodMultipleOfSource & validateGeneratorParameterSemantics
const periodRule = {
  enabled_field: 'enable_periodic_growth',
  period_field: 'growth_period',
  source_field: 'source',
}
const periodSchema = {
  period_multiple_of_source: periodRule,
  properties: { growth_period: { type: 'string', default: 'year' } },
}
const periodCols = [
  { datasetId: 11, datasetName: 'day24', column: 'load', unit: 'kW', resolution: '1h', rowCount: 24, sourceMode: 'data_raw', isPriceSeries: false, isGenerator: false, hasVersions: true },
  { datasetId: 12, datasetName: 'week168', column: 'load', unit: 'kW', resolution: '1h', rowCount: 168, sourceMode: 'data_raw', isPriceSeries: false, isGenerator: false, hasVersions: true },
  { datasetId: 13, datasetName: 'pending_full', column: 'load', unit: 'kW', resolution: '1h', rowCount: null, sourceMode: 'data_full', isPriceSeries: false, isGenerator: true, hasVersions: false },
]
const baseline1h = { resolution: '1h', start_year: 2025, operation_years: 1 }

assert.equal(
  validatePeriodMultipleOfSource(
    { source: { dataset_id: 11, column: 'load' }, enable_periodic_growth: true, growth_period: 'year' },
    periodRule, periodSchema.properties, periodCols, baseline1h, 'en',
  ),
  null,
)
assert.equal(
  validatePeriodMultipleOfSource(
    { source: { dataset_id: 13, column: 'load' }, enable_periodic_growth: true, growth_period: 'year' },
    periodRule, periodSchema.properties, periodCols, baseline1h, 'en',
  ),
  null,
)
const badPeriodErr = validatePeriodMultipleOfSource(
  { source: { dataset_id: 12, column: 'load' }, enable_periodic_growth: true, growth_period: 'year' },
  periodRule, periodSchema.properties, periodCols, baseline1h, 'zh',
)
assert.match(badPeriodErr ?? '', /整数倍/)
assert.equal(
  validateGeneratorParameterSemantics(
    periodSchema,
    { source: { dataset_id: 12, column: 'load' }, enable_periodic_growth: false, growth_period: 'year' },
    periodCols, baseline1h, 'en',
  ),
  null,
)
assert.match(
  validateGeneratorParameterSemantics(
    scheduleSchema,
    { periods: halfHourSchedule },
    [], baseline1h, 'en',
  ) ?? '',
  /:30/,
)

// Formula generator: deriveStaticOutputPreview (from_references source_mode & from_param column name)
const formulaPlugin = {
  parameters_schema: {
    equal_length_inputs: { inputs_field: 'inputs', source_field: 'source' },
    properties: {
      inputs: {
        type: 'array',
        items: {
          type: 'object',
          properties: {
            alias: { type: 'string' },
            source: { type: 'object', data_reference: { kind: 'dataset_column', allowed_modes: ['data_raw', 'data_full'] } },
          },
        },
      },
      expression: {
        type: 'string',
        formula_expression: { inputs_field: 'inputs', alias_field: 'alias', source_field: 'source' },
      },
      output_column: { type: 'string', default: 'result' },
      output_unit: { type: 'string', default: '1' },
    },
  },
  output_contract: {
    schema: 'ies.device-data',
    source_mode: { from_references: 'inputs' },
    kind: 'fixed_columns',
    columns: [{ name: { from_param: 'output_column' }, unit: { from_param: 'output_unit' } }],
  },
}

const formulaDefaults = buildDefaultGeneratorParameters(formulaPlugin.parameters_schema)
assert.equal(formulaDefaults.inputs[0].alias, 'x1')
assert.equal(suggestFormulaAlias(['x1'], ['max', 'hour_of_day'], 'hour_of_day'), 'x2')
assert.equal(suggestFormulaAlias(['x1'], ['max'], 'pv_output'), 'pv_output')

const formulaCols = [
  { datasetId: 21, datasetName: 'raw_load', column: 'elec', unit: 'kW', resolution: '1h', rowCount: 24, sourceMode: 'data_raw', isPriceSeries: false, isGenerator: false, hasVersions: true },
  { datasetId: 22, datasetName: 'raw_pv', column: 'pv', unit: 'kW', resolution: '1h', rowCount: 24, sourceMode: 'data_raw', isPriceSeries: false, isGenerator: false, hasVersions: true },
  { datasetId: 23, datasetName: 'full_load', column: 'elec', unit: 'kW', resolution: '1h', rowCount: 8760, sourceMode: 'data_full', isPriceSeries: false, isGenerator: false, hasVersions: true },
  { datasetId: 24, datasetName: 'pending_full', column: 'pv', unit: 'kW', resolution: '1h', rowCount: null, sourceMode: 'data_full', isPriceSeries: false, isGenerator: true, hasVersions: false },
  { datasetId: 26, datasetName: 'short_full', column: 'elec', unit: 'kW', resolution: '1h', rowCount: 24, sourceMode: 'data_full', isPriceSeries: false, isGenerator: false, hasVersions: true },
  { datasetId: 25, datasetName: 'half_hour', column: 'elec', unit: 'kW', resolution: '30min', rowCount: 24, sourceMode: 'data_raw', isPriceSeries: false, isGenerator: false, hasVersions: true },
]

assert.deepEqual(
  deriveStaticOutputPreview(
    formulaPlugin,
    {
      inputs: [
        { alias: 'a', source: { dataset_id: 23, column: 'elec' } },
        { alias: 'b', source: { dataset_id: 24, column: 'pv' } },
      ],
      output_column: 'net_load',
      output_unit: 'kW',
    },
    formulaCols,
  ),
  { schema: 'ies.device-data', sourceMode: 'data_full', columns: [{ name: 'net_load', unit: 'kW' }] },
)
assert.equal(
  deriveStaticOutputPreview(
    formulaPlugin,
    {
      inputs: [{ alias: 'a', source: { dataset_id: 26, column: 'elec' } }],
      output_column: 'net_load',
      output_unit: 'kW',
    },
    formulaCols,
    baseline1h,
  ).sourceMode,
  'data_raw',
)
assert.deepEqual(
  deriveStaticOutputPreview(
    formulaPlugin,
    {
      inputs: [
        { alias: 'a', source: { dataset_id: 21, column: 'elec' } },
        { alias: 'b', source: { dataset_id: 22, column: 'pv' } },
      ],
    },
    formulaCols,
  ),
  { schema: 'ies.device-data', sourceMode: 'data_raw', columns: [{ name: 'result', unit: '1' }] },
)
assert.equal(
  deriveStaticOutputPreview(formulaPlugin, { inputs: [{ alias: 'x1', source: { dataset_id: '', column: '' } }] }, formulaCols).sourceMode,
  '',
)

// validateEqualLengthInputs
const eqRule = formulaPlugin.parameters_schema.equal_length_inputs
assert.equal(
  validateEqualLengthInputs(
    { inputs: [{ alias: 'a', source: { dataset_id: 21, column: 'elec' } }, { alias: 'b', source: { dataset_id: 22, column: 'pv' } }] },
    eqRule, formulaCols, baseline1h, 'en',
  ),
  null,
)
assert.equal(
  validateEqualLengthInputs(
    { inputs: [{ alias: 'a', source: { dataset_id: 23, column: 'elec' } }, { alias: 'b', source: { dataset_id: 24, column: 'pv' } }] },
    eqRule, formulaCols, baseline1h, 'en',
  ),
  null,
)
assert.match(
  validateEqualLengthInputs(
    { inputs: [{ alias: 'a', source: { dataset_id: 21, column: 'elec' } }, { alias: 'b', source: { dataset_id: 23, column: 'elec' } }] },
    eqRule, formulaCols, baseline1h, 'en',
  ) ?? '',
  /lengths differ/i,
)
assert.match(
  validateEqualLengthInputs(
    { inputs: [{ alias: 'a', source: { dataset_id: 21, column: 'elec' } }, { alias: 'b', source: { dataset_id: 25, column: 'elec' } }] },
    eqRule, formulaCols, baseline1h, 'en',
  ) ?? '',
  /resolution/i,
)

// validateFormulaExpression & validateGeneratorParameterSemantics
const formulaRule = formulaPlugin.parameters_schema.properties.expression.formula_expression
const validFormulaParams = {
  inputs: [
    { alias: 'load', source: { dataset_id: 21, column: 'elec' } },
    { alias: 'pv', source: { dataset_id: 22, column: 'pv' } },
  ],
  expression: 'max(load - pv, 0) + if_else(0 <= hour_of_day < 12 and not (month == 1), clip(-pv ** 2, -10, 0), round(load, 2))',
}
assert.equal(validateFormulaExpression(validFormulaParams, 'expression', formulaRule, 'en'), null)
assert.equal(
  validateFormulaExpression({ ...validFormulaParams, expression: 'load / pv if pv > 0 else 0' }, 'expression', formulaRule, 'en'),
  null,
)
assert.equal(
  validateGeneratorParameterSemantics(formulaPlugin.parameters_schema, validFormulaParams, formulaCols, baseline1h, 'en'),
  null,
)
for (const [expr, pattern] of [
  ['unknown_id + 1', /Unknown identifier/i],
  ['eval(load)', /not allowed/i],
  ['load.__class__', /Unsupported character/i],
  ['load[0]', /Unsupported character/i],
  ['abs(load, pv)', /argument/i],
  ['clip(load, 0)', /argument/i],
  ['max(load)', /argument/i],
  ['(load + pv', /Unmatched parenthesis/i],
  ['load + pv)', /Unmatched closing/i],
  ['load + True', /keyword/i],
]) {
  assert.match(
    validateFormulaExpression({ ...validFormulaParams, expression: expr }, 'expression', formulaRule, 'en') ?? '',
    pattern,
    expr,
  )
}
for (const [inputs, pattern] of [
  [[{ alias: 'a' }, { alias: 'a' }], /Duplicate/i],
  [[{ alias: 'for' }], /reserved keyword/i],
  [[{ alias: 'hour_of_day' }], /shadows/i],
  [[{ alias: 'max' }], /shadows/i],
]) {
  assert.match(
    validateFormulaExpression({ inputs, expression: 'step' }, 'expression', formulaRule, 'en') ?? '',
    pattern,
  )
}
