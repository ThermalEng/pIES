import assert from 'node:assert/strict'
import {
  factorUnitCompatible,
  parseUnitDims,
  unitsCompatible,
} from '../src/shared/unitDimensions.ts'
import {
  carrierColor,
  carrierEdgeOffset,
  carrierHash,
  formatCarrierFallback,
  formatCarrierLabel,
} from '../src/pages/model/canvasModel.ts'

// 1. kgce / tce strictly under energy dimension (never mass)
assert.deepEqual(parseUnitDims('kgce'), { energy: 1 })
assert.deepEqual(parseUnitDims('tce'), { energy: 1 })
assert.deepEqual(parseUnitDims('千克标准煤'), { energy: 1 })
assert.deepEqual(parseUnitDims('吨标准煤'), { energy: 1 })

assert.equal(unitsCompatible('kgce', ['kWh']), true)
assert.equal(unitsCompatible('tce', ['GJ']), true)
assert.equal(unitsCompatible('kgce', ['tce']), true)
assert.equal(unitsCompatible('kgce', ['kg']), false)
assert.equal(unitsCompatible('tce', ['t']), false)
assert.equal(unitsCompatible('tce', ['tCO2']), false)
assert.equal(unitsCompatible('kgce', ['kgCO2']), false)

// Dimensional algebra: kWh*(kgce/kWh)->tce, m³*(kgce/m³)->tce, (tCO2/tce)*tce->tCO2
assert.equal(factorUnitCompatible('kW', 'integrate_step', 'kgce/kWh', 'tce'), true)
assert.equal(factorUnitCompatible('m³/h', 'integrate_step', 'kgce/m³', 'tce'), true)
assert.equal(factorUnitCompatible('tce', 'sum_step', 'tCO2/tce', 'tCO2'), true)
assert.equal(factorUnitCompatible('kW', 'integrate_step', 'tCO2/tce', 'tCO2'), true)
assert.equal(factorUnitCompatible('kW', 'integrate_step', 'kgCO2/kg', 'tCO2'), false)

// 2. Official carrier colors preserved; custom carriers get deterministic high-contrast fallback
assert.equal(carrierColor('electricity'), 'var(--ies-carrier-electricity)')
assert.equal(carrierColor('heat'), 'var(--ies-carrier-heat)')
assert.equal(carrierColor('cool'), 'var(--ies-carrier-cool)')
assert.equal(carrierColor('cooling'), 'var(--ies-carrier-cool)')
assert.equal(carrierColor('gas'), 'var(--ies-carrier-gas)')
assert.equal(carrierColor('solar'), 'var(--ies-color-text-muted)')
assert.equal(carrierColor('wind'), 'var(--ies-color-text-muted)')

for (const custom of ['steam_high', 'steam_low', 'waste_heat', 'hydrogen', 'electricity_dc']) {
  const c1 = carrierColor(custom)
  const c2 = carrierColor(custom.toUpperCase())
  assert.match(c1, /^var\(--ies-carrier-custom-[0-7]\)$/)
  assert.equal(c1, c2)
  assert.equal(carrierHash(custom), carrierHash(custom))
  assert.ok([22, 32, 42, 48].includes(carrierEdgeOffset(custom)))
}

// 3. Readable fallback labels & official localized keys
assert.equal(formatCarrierFallback('steam_high'), 'Steam High')
assert.equal(formatCarrierFallback('electricity_dc'), 'Electricity DC')
assert.equal(formatCarrierFallback('hydrogen'), 'Hydrogen')
assert.equal(formatCarrierFallback('waste_heat_lp'), 'Waste Heat LP')

const resolveKey = (key) => `i18n:${key}`
assert.equal(formatCarrierLabel('electricity', resolveKey), 'i18n:ies.modeling.port_electric')
assert.equal(formatCarrierLabel('heat', resolveKey), 'i18n:ies.modeling.port_thermal')
assert.equal(formatCarrierLabel('cool', resolveKey), 'i18n:ies.modeling.port_cooling')
assert.equal(formatCarrierLabel('cooling', resolveKey), 'i18n:ies.modeling.port_cooling')
assert.equal(formatCarrierLabel('gas', resolveKey), 'i18n:ies.modeling.port_fuel')
assert.equal(formatCarrierLabel('wind', resolveKey), 'i18n:port.wind')
assert.equal(formatCarrierLabel('steam_high', resolveKey), 'Steam High')
assert.equal(formatCarrierLabel('electricity_dc', resolveKey), 'Electricity DC')

console.log('phase0_carriers_units: ALL PASSED')
