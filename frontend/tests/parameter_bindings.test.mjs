import assert from 'node:assert/strict'
import {
  buildDefaultStructuredItem, collectComputationDataColumnOptions, collectFactorColumnOptions,
  collectProjectDeviceOptions, collectProjectPortOptions, copyFactorPresetValue, copyParameterPresetValues,
  decodeDatasetColumnKey, decodeProjectRefValue, encodeDatasetColumnKey, encodeProjectRefValue,
  hasBindingAnnotation, partitionFactorPresetsForPort, readComputationDataReference, readFactorReference,
  readProjectReference, resolveBoundPortInfo, collectUsedProjectKeysAtPath,
} from '../src/features/config/parameterBindings.ts'

const schema = { $defs: {
  meter: { type: 'object', project_reference: {
    kind: 'device_interface', allowed_categories: ['generation'], allowed_carriers: ['electricity'],
    allowed_interface_types: ['out'], unit_compatible_with: 'MW', unique_targets: true,
  } },
} }
const meter = { $ref: '#/$defs/meter' }
const rate = { factor_reference: {
  port_field: 'meter', product_unit_compatible_with: 'm³', port_aggregation: 'integrate_step',
  allowed_modes: ['data_full', 'data_repeat'],
} }
const climate = { type: 'object', properties: {
  losses: { type: 'object', data_reference: { kind: 'dataset_column' } },
} }
const row = { type: 'object', required: ['meter', 'rate'], properties: {
  meter, rate, climate, weight: { type: 'number', default: 1 },
} }
assert.ok(hasBindingAnnotation(schema, { items: row }))
assert.equal(hasBindingAnnotation(schema, { items: { type: 'string' } }), false)
assert.deepEqual(buildDefaultStructuredItem(schema, row), {
  meter: { instance_id: '', interface: '' }, rate: { kind: 'constant', value: 0, unit: '' }, weight: 1,
})
// Optional references stay absent. Only explicit defaults survive without required.
assert.deepEqual(buildDefaultStructuredItem(schema, { type: 'object', properties: row.properties }), { weight: 1 })
const stations = [
  { climate: { site: { meter: { instance_id: 'grid_a', interface: 'net' } } } },
  { 'climate.site': { meter: { instance_id: 'wind', interface: 'net' } } },
  {},
]
assert.deepEqual(collectUsedProjectKeysAtPath(stations, ['climate', 'site', 'meter'], 'device_interface'),
  new Set(['grid_a::net']))
assert.deepEqual(collectUsedProjectKeysAtPath(stations, ['climate.site', 'meter'], 'device_interface'),
  new Set(['wind::net']))
const constraint = readProjectReference(schema, meter)
assert.equal(constraint.uniqueTargets, true)
const factor = readFactorReference(schema, rate)
const port = { type: 'out', carrier: 'electricity', unit: 'kW' }
const unit = { name: 'wind', ref: 'wind', category: 'generation', interfaces: {
  net: port, incoming: { ...port, type: 'in' }, gas: { ...port, carrier: 'gas' }, total: { ...port, unit: 'kWh' },
} }
const devices = [unit, { ...unit, name: 'pump', ref: 'pump', category: 'load' }]
const options = collectProjectPortOptions(devices, constraint)
assert.deepEqual(options.map(o => [o.instanceId, o.interfaceId]), [['wind', 'net']])
const target = { instance_id: 'wind', interface: 'net' }
assert.deepEqual(decodeProjectRefValue(constraint.kind, encodeProjectRefValue(constraint.kind, target)), target)
const bound = resolveBoundPortInfo(devices, { meter: target }, factor.portField)
assert.equal(bound.unit, 'kW')
const preset = { id: 'wet', carrier: 'electricity', unit: 'm³/MWh', value: 0.45 }
const wrongCarrier = { ...preset, carrier: 'gas' }
const wrongUnit = { ...preset, unit: 'CNY/kWh' }
assert.deepEqual(partitionFactorPresetsForPort([preset, wrongCarrier, wrongUnit], bound, factor),
  { compatible: [preset], other: [wrongCarrier, wrongUnit] })
assert.deepEqual(copyFactorPresetValue(preset), { kind: 'constant', value: 0.45, unit: 'm³/MWh' })
const values = { costs: [{ multiplier: 2 }] }
const applied = copyParameterPresetValues({ mode: 'water' }, values)
applied.costs[0].multiplier = 3
assert.equal(applied.mode, 'water')
assert.equal(values.costs[0].multiplier, 2)

const datasets = [{ id: 1 }, { id: 2 }, { id: 3, generator_recipe: { declared_output: {
  schema: 'ies.device-data', source_mode: 'data_raw', columns: [{ name: 'rain', unit: 'm³/MWh' }],
} } }]
const units = { rain: 'm³/MWh', tariff: 'CNY/MWh' }
const versions = {
  1: { units, quality_report: { source_mode: 'data_full' } },
  2: { units, quality_report: { source_mode: 'data_raw' } },
}
const data = readComputationDataReference(schema, {
  data_reference: { kind: 'dataset_column', unit_compatible_with: 'm³/kWh' },
})
assert.ok(!data.allowedModes.includes('data_raw'))
for (const cols of [collectFactorColumnOptions(datasets, versions, bound, factor),
  collectComputationDataColumnOptions(datasets, versions, data)]) {
  assert.deepEqual(cols.map(c => [c.datasetId, c.column]), [[1, 'rain']])
}
const column = { dataset_id: 1, column: 'rain' }
assert.deepEqual(decodeDatasetColumnKey(encodeDatasetColumnKey(column)), column)

// Assembly identifiers come from the project view, including the generated fallback for Chinese names.
const renamed = [{ ...unit, name: '一号风机', ref: 'dx0', display_name: '一号风机' }]
const deviceRef = readProjectReference(schema, { project_reference: { kind: 'device' } })
assert.deepEqual({
  device: collectProjectDeviceOptions(renamed, deviceRef)[0].instanceId,
  port: collectProjectPortOptions(renamed, constraint)[0].instanceId,
  resolved: resolveBoundPortInfo(renamed, { meter: { ...target, instance_id: 'dx0' } }, 'meter')?.unit,
}, { device: 'dx0', port: 'dx0', resolved: 'kW' })
