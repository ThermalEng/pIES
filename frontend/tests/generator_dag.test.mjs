import assert from 'node:assert/strict'
import {
  buildDefaultGeneratorParameters, collectSelectableColumns, deriveStaticOutputPreview,
  extractRecipeReferencedDatasetIds, findDescendantDatasetIds, readDataReferenceConstraint,
  driverUnitDims, factorUnitCompatible, unitsCompatible,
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
