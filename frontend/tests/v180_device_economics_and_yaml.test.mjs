/**
 * 1.8.0-S4 前端单测（YAML/JSON 解析与梯度计价凸性判定）：
 * 1. shared/yamlDoc.ts: YAML 1.2 + 粘贴 JSON 双兼容解析，保留十进制原子 value/ratio 原文，拒绝非映射/语法错误；
 * 2. DeviceEconomicsEditor: isTieredPricingNonConvex 凸/非凸判定（购入递减 & 售出递增）。
 */

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const yamlDoc = require('/tmp/v180-yaml-doc.cjs')
const econEditor = require('/tmp/v180-econ-editor.cjs')

// 1. YAML + JSON parsing & decimal string preservation
{
  const yamlInput = [
    'schema: ies.finance-profile',
    'schema_version: "1.0.0"',
    'tax_categories:',
    '  op_elec:',
    '    kind: operating',
    '    vat_rate:',
    '      value: 0.1300',
    '      unit: "1"',
    '    deductible_ratio:',
    '      value: 1',
    '      unit: "1"',
  ].join('\n')
  const parsed = yamlDoc.parseYamlOrJsonObject(yamlInput)
  assert.equal(parsed.errorKind, null)
  assert.equal(parsed.value.tax_categories.op_elec.vat_rate.value, '0.1300')
  assert.equal(parsed.value.tax_categories.op_elec.deductible_ratio.value, '1')

  // Pasted JSON works identically
  const jsonParsed = yamlDoc.parseYamlOrJsonObject('{"schema":"ies.finance-overrides","profile_id":"cn"}')
  assert.equal(jsonParsed.errorKind, null)
  assert.equal(jsonParsed.value.profile_id, 'cn')

  // Round-trip serialization
  const dumped = yamlDoc.serializeYamlDoc(parsed.value)
  assert.ok(dumped.includes('schema: ies.finance-profile'))
  assert.deepEqual(yamlDoc.parseYamlOrJsonObject(dumped).value, parsed.value)

  // Errors
  assert.equal(yamlDoc.parseYamlOrJsonObject('   ').errorKind, 'empty')
  assert.equal(yamlDoc.parseYamlOrJsonObject('[1, 2, 3]').errorKind, 'not_object')
  assert.equal(yamlDoc.parseYamlOrJsonObject('a: [unclosed').errorKind, 'syntax')
}

// 2. Tiered pricing convexity detection
{
  const inc = [
    { up_to: { value: '1000', unit: 'kWh' }, price: { value: '0.5', unit: 'CNY/kWh' } },
    { up_to: null, price: { value: '0.9', unit: 'CNY/kWh' } },
  ]
  const dec = [
    { up_to: { value: '1000', unit: 'kWh' }, price: { value: '0.9', unit: 'CNY/kWh' } },
    { up_to: null, price: { value: '0.5', unit: 'CNY/kWh' } },
  ]
  assert.equal(econEditor.isTieredPricingNonConvex('purchase', inc), false)
  assert.equal(econEditor.isTieredPricingNonConvex('purchase', dec), true)
  assert.equal(econEditor.isTieredPricingNonConvex('sale', dec), false)
  assert.equal(econEditor.isTieredPricingNonConvex('sale', inc), true)

  // Mixed units across tiers do not falsely compare raw un-converted numbers
  const mixedUnits = [
    { up_to: { value: '1000', unit: 'kWh' }, price: { value: '0.5', unit: 'CNY/kWh' } },
    { up_to: null, price: { value: '600', unit: 'CNY/MWh' } },
  ]
  assert.equal(econEditor.isTieredPricingNonConvex('sale', mixedUnits), false)
  assert.equal(econEditor.defaultEnergyVolumeUnit('kW'), 'kWh')
  assert.equal(econEditor.defaultEnergyVolumeUnit('m3/h'), 'm3')
  assert.equal(econEditor.defaultEnergyVolumeUnit('Nm3/h'), 'Nm3')

  // Boundary port physical direction -> default contract tariff direction
  assert.equal(econEditor.defaultTariffDirectionForPort('out'), 'purchase')
  assert.equal(econEditor.defaultTariffDirectionForPort('in'), 'sale')
  assert.equal(econEditor.defaultTariffDirectionForPort('bidirectional'), null)
  assert.equal(econEditor.defaultTariffDirectionForPort('predefined'), null)
  assert.equal(econEditor.defaultTariffDirectionForPort('blind'), null)
  assert.equal(econEditor.isTariffEligiblePort({ direction: 'out' }), true)
  assert.equal(econEditor.isTariffEligiblePort({ direction: 'in' }), true)
  assert.equal(econEditor.isTariffEligiblePort({ direction: 'bidirectional' }), false)
  assert.equal(econEditor.isTariffEligiblePort({ direction: 'predefined' }), false)
}

// 4. Empty vs malformed economics distinction (never wipe invalid YAML like `construction: 1000` to null)
{
  assert.equal(econEditor.isEmptyEconomics({}), true)
  assert.equal(econEditor.isEmptyEconomics({ energy_tariffs: {} }), true)
  assert.equal(econEditor.isEmptyEconomics({ construction: [], maintenance: [] }), true)
  assert.equal(econEditor.isEmptyEconomics({ construction: 1000 }), false)
  assert.equal(econEditor.isEmptyEconomics({ construction: null }), false)
  assert.equal(econEditor.isEmptyEconomics({ energy_tariffs: 'bad' }), false)
  assert.equal(econEditor.isEmptyEconomics({ maintenance: {} }), false)
  assert.equal(econEditor.isEmptyEconomics({ unexpected: [] }), false)
}

// 5. annual_series year key collision protection & single-year deletion
{
  const sched = {
    '5': { value: '1000', unit: 'CNY' },
    '10': { value: '2000', unit: 'CNY' },
  }
  const dup = econEditor.renameAnnualSeriesYear(sched, '5', '10')
  assert.equal(dup.ok, false)
  assert.equal(dup.reason, 'duplicate')
  assert.equal(dup.conflictYear, '10')
  // Original schedule untouched
  assert.deepEqual(Object.keys(sched), ['5', '10'])

  const renamed = econEditor.renameAnnualSeriesYear(sched, '5', '6')
  assert.equal(renamed.ok, true)
  assert.deepEqual(Object.keys(renamed.schedule), ['6', '10'])
  assert.equal(renamed.schedule['6'].value, '1000')
  assert.equal(renamed.schedule['10'].value, '2000')

  const removed = econEditor.removeAnnualSeriesYear(renamed.schedule, '6')
  assert.deepEqual(Object.keys(removed), ['10'])
  assert.equal(removed['10'].value, '2000')
}

// 3. Minimal form-representability guard for valid-syntax incomplete economics YAML
{
  const incompleteMissingPricing = yamlDoc.parseYamlOrJsonObject(
    'energy_tariffs:\n  electricity_import:\n    direction: purchase\n',
  )
  assert.equal(incompleteMissingPricing.errorKind, null)
  assert.equal(
    econEditor.checkFormRepresentableEconomics('existing', incompleteMissingPricing.value),
    'energy_tariffs.electricity_import.tax_category',
  )

  const missingPricingOnly = yamlDoc.parseYamlOrJsonObject(
    'energy_tariffs:\n  electricity_import:\n    direction: purchase\n    tax_category: op_elec\n',
  )
  assert.equal(
    econEditor.checkFormRepresentableEconomics('existing', missingPricingOnly.value),
    'energy_tariffs.electricity_import.pricing',
  )

  const nullPortEntry = yamlDoc.parseYamlOrJsonObject('energy_tariffs:\n  electricity_import: null\n')
  assert.equal(
    econEditor.checkFormRepresentableEconomics('existing', nullPortEntry.value),
    'energy_tariffs.electricity_import',
  )

  const validExisting = yamlDoc.parseYamlOrJsonObject([
    'energy_tariffs:',
    '  electricity_import:',
    '    direction: purchase',
    '    tax_category: op_elec',
    '    pricing:',
    '      kind: constant',
    '      value: { value: "0.65", unit: CNY/kWh }',
    '    max_capacity_charge:',
    '      rate: { value: "30", unit: CNY/kW }',
  ].join('\n'))
  assert.equal(econEditor.checkFormRepresentableEconomics('existing', validExisting.value), null)

  const incompleteMaint = yamlDoc.parseYamlOrJsonObject(
    'maintenance:\n  - id: om1\n    kind: annual_constant\n    tax_category: op_maint\n',
  )
  assert.equal(
    econEditor.checkFormRepresentableEconomics('new', incompleteMaint.value),
    'maintenance[0].unit_cost',
  )

  const validNew = yamlDoc.parseYamlOrJsonObject([
    'construction:',
    '  - id: equip',
    '    tax_category: cap_equip',
    '    fixed: { value: "1000", unit: CNY }',
    'maintenance:',
    '  - id: om1',
    '    kind: annual_constant',
    '    tax_category: op_maint',
    '    unit_cost: { value: "50", unit: CNY/a }',
  ].join('\n'))
  assert.equal(econEditor.checkFormRepresentableEconomics('new', validNew.value), null)

  // Unbound / cleared pricing.dataset_version_id after cross-resolution prototype clone must remain form-editable
  const unboundTimeSeries = yamlDoc.parseYamlOrJsonObject([
    'energy_tariffs:',
    '  electricity_import:',
    '    direction: purchase',
    '    tax_category: op_elec',
    '    pricing:',
    '      kind: time_series',
    '      mode: data_full',
    '      dataset_version_id: null',
  ].join('\n'))
  assert.equal(econEditor.checkFormRepresentableEconomics('existing', unboundTimeSeries.value), null)

  // Retired monthly_daily pricing is no longer form-representable
  const retiredMonthlyDaily = yamlDoc.parseYamlOrJsonObject([
    'energy_tariffs:',
    '  electricity_import:',
    '    direction: purchase',
    '    tax_category: op_elec',
    '    pricing:',
    '      kind: monthly_daily',
    '      months:',
    '        "1": {}',
  ].join('\n'))
  assert.equal(
    econEditor.checkFormRepresentableEconomics('existing', retiredMonthlyDaily.value),
    'energy_tariffs.electricity_import.pricing.kind',
  )

  const invalidVid = yamlDoc.parseYamlOrJsonObject([
    'energy_tariffs:',
    '  electricity_import:',
    '    direction: purchase',
    '    tax_category: op_elec',
    '    pricing:',
    '      kind: time_series',
    '      mode: data_full',
    '      dataset_version_id: "not-an-int"',
  ].join('\n'))
  assert.equal(
    econEditor.checkFormRepresentableEconomics('existing', invalidVid.value),
    'energy_tariffs.electricity_import.pricing.dataset_version_id',
  )
}

console.log('1.8.0 YAML decimal preservation, tiered convexity, and form representability checks passed')
