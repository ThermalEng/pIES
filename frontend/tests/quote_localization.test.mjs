/**
 * Slice 3 Copy-on-Drop 报价本地化 5 步优先级、汇率校验与多币种 ISO 格式化单元测试。
 *
 * 运行入口（Docker，与 CI 一致）：
 *   bash .github/ci/test-frontend-logic.sh quote_localization.test.mjs
 */

import assert from 'node:assert/strict'
import {
  divideDecimalByRate,
  evaluatePrototypeQuoteLocalization,
  isValidPositiveDecimalRate,
} from '../src/features/modeling/quoteLocalization.ts'
import { formatMoney } from '../src/lib/format.ts'

function makeProto(economicsSummary, hasEconomics = true) {
  return {
    id: 1,
    stable_id: 'acme.device.demo',
    kind: 'device_model',
    version: '1',
    metadata: {
      device_summary: {
        has_economics: hasEconomics,
        economics_summary: hasEconomics ? economicsSummary : null,
      },
    },
  }
}

// 1. Step 1: No economics -> direct
{
  const dec = evaluatePrototypeQuoteLocalization(makeProto(null, false), {
    projectCurrency: 'USD',
    projectRegion: 'US',
    projectPriceBasis: 'tax_exclusive',
    projectExchangeRates: {},
  })
  assert.equal(dec.action, 'direct')
}

// 2. Step 2: Cross-region energy tariff (even same currency & same basis, e.g. DE -> FR EUR) -> confirm_local_tariff
{
  const deGrid = makeProto({
    currency: 'EUR',
    quote_region: 'DE',
    price_basis: 'tax_exclusive',
    energy_tariffs: [{ interface: 'elec_in', direction: 'purchase', pricing_kind: 'time_series' }],
  })
  const dec = evaluatePrototypeQuoteLocalization(deGrid, {
    projectCurrency: 'EUR',
    projectRegion: 'FR',
    projectPriceBasis: 'tax_exclusive',
    projectExchangeRates: {},
  })
  assert.equal(dec.action, 'confirm_local_tariff')
  assert.equal(dec.crossRegion, true)
  assert.equal(dec.hasEnergyTariffs, true)
  assert.equal(dec.hasPriceSeries, true)
}

// 3. Step 3: Price basis mismatch or unknown -> confirm_basis (blocks silent drop even with saved FX rate)
{
  const cnPv = makeProto({
    currency: 'CNY',
    quote_region: 'CN-Mainland',
    price_basis: 'tax_inclusive',
    construction: [{ id: 'equip' }],
  })
  const mismatch = evaluatePrototypeQuoteLocalization(cnPv, {
    projectCurrency: 'USD',
    projectRegion: 'CN-Mainland',
    projectPriceBasis: 'tax_exclusive',
    projectExchangeRates: { CNY: '7.20' },
  })
  assert.equal(mismatch.action, 'confirm_basis')
  assert.equal(mismatch.basisMismatch, true)
  assert.equal(mismatch.currencyMismatch, true)

  const unknownBasis = makeProto({
    currency: 'CNY',
    quote_region: 'CN-Mainland',
    price_basis: null,
    construction: [{ id: 'equip' }],
  })
  const decUnknown = evaluatePrototypeQuoteLocalization(unknownBasis, {
    projectCurrency: 'CNY',
    projectRegion: 'CN-Mainland',
    projectPriceBasis: 'tax_inclusive',
    projectExchangeRates: {},
  })
  assert.equal(decUnknown.action, 'confirm_basis')
}

// 4. Step 4: Currency mismatch -> same-region + saved rate => auto_fx; cross-region or no saved rate => confirm_fx
{
  const cnPv = makeProto({
    currency: 'CNY',
    quote_region: 'CN-Mainland',
    price_basis: 'tax_inclusive',
    construction: [{ id: 'equip' }],
  })
  const autoFx = evaluatePrototypeQuoteLocalization(cnPv, {
    projectCurrency: 'USD',
    projectRegion: 'CN-Mainland',
    projectPriceBasis: 'tax_inclusive',
    projectExchangeRates: { CNY: '7.20' },
  })
  assert.equal(autoFx.action, 'auto_fx')
  assert.equal(autoFx.savedExchangeRate, '7.20')

  const crossRegionFx = evaluatePrototypeQuoteLocalization(cnPv, {
    projectCurrency: 'USD',
    projectRegion: 'US',
    projectPriceBasis: 'tax_inclusive',
    projectExchangeRates: { CNY: '7.20' },
  })
  assert.equal(crossRegionFx.action, 'confirm_fx')

  const missingRateFx = evaluatePrototypeQuoteLocalization(cnPv, {
    projectCurrency: 'USD',
    projectRegion: 'CN-Mainland',
    projectPriceBasis: 'tax_inclusive',
    projectExchangeRates: {},
  })
  assert.equal(missingRateFx.action, 'confirm_fx')
  assert.equal(missingRateFx.savedExchangeRate, null)
}

// 5. Step 5: Matched currency, region, and price_basis -> direct
{
  const cnPv = makeProto({
    currency: 'CNY',
    quote_region: 'CN-Mainland',
    price_basis: 'tax_inclusive',
    construction: [{ id: 'equip' }],
  })
  const dec = evaluatePrototypeQuoteLocalization(cnPv, {
    projectCurrency: 'CNY',
    projectRegion: 'CN-Mainland',
    projectPriceBasis: 'tax_inclusive',
    projectExchangeRates: {},
  })
  assert.equal(dec.action, 'direct')
}

// 6. Positive decimal exchange rate validator
assert.equal(isValidPositiveDecimalRate('7.20'), true)
assert.equal(isValidPositiveDecimalRate(' 150 '), true)
assert.equal(isValidPositiveDecimalRate('0.0067'), true)
assert.equal(isValidPositiveDecimalRate('0'), false)
assert.equal(isValidPositiveDecimalRate('0.00'), false)
assert.equal(isValidPositiveDecimalRate('-7.20'), false)
assert.equal(isValidPositiveDecimalRate('1e2'), false)
assert.equal(isValidPositiveDecimalRate('abc'), false)
assert.equal(isValidPositiveDecimalRate(''), false)

// 7. ISO currency display in formatMoney (CNY vs JPY never collide on ¥)
for (const code of ['CNY', 'USD', 'EUR', 'JPY', 'GBP']) {
  const formatted = formatMoney(1234.5, code)
  assert.ok(formatted.startsWith(`${code} `), `Expected ISO prefix ${code}, got ${formatted}`)
}
assert.notEqual(formatMoney(1000, 'CNY'), formatMoney(1000, 'JPY'))

// 8. Energy tariff prices can be negative. FX quotes round half up at four places.
assert.equal(divideDecimalByRate('0.01', '8'), '0.0013')
assert.equal(divideDecimalByRate('-0.01', '8'), '-0.0013')

console.log('quote_localization.test.mjs passed')
