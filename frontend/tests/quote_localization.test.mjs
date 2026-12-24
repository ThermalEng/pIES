/**
 * Slice 3 无汇率多地区报价展示、地区旗帜派生、只读参考报价与多币种 ISO 格式化单元测试。
 *
 * 运行入口（Docker，与 CI 一致）：
 *   bash .github/ci/test-frontend-logic.sh quote_localization.test.mjs
 */

import assert from 'node:assert/strict'
import {
  buildReferenceQuotes,
  formatRegionBadge,
} from '../src/features/modeling/quoteLocalization.ts'
import { formatMoney } from '../src/lib/format.ts'
import {
  SUPPORTED_CURRENCIES,
  computeProjectHorizonSteps,
  normalizeCurrencyUnitHead,
  regionCodeToFlagEmoji,
  stepsPerDayForResolution,
} from '../src/shared/units.ts'

// 1. Generic ISO-2 -> Unicode Regional Indicator flag emoji derivation
assert.equal(regionCodeToFlagEmoji('CN-Mainland'), '🇨🇳')
assert.equal(regionCodeToFlagEmoji('US'), '🇺🇸')
assert.equal(regionCodeToFlagEmoji('US-CA'), '🇺🇸')
assert.equal(regionCodeToFlagEmoji('EU'), '🇪🇺')
assert.equal(regionCodeToFlagEmoji('DE'), '🇩🇪')
assert.equal(regionCodeToFlagEmoji('JP'), '🇯🇵')
assert.equal(regionCodeToFlagEmoji('GB'), '🇬🇧')
assert.equal(regionCodeToFlagEmoji('CUSTOM'), null)
assert.equal(regionCodeToFlagEmoji('cn-mainland'), null)
assert.equal(regionCodeToFlagEmoji('USA'), null)
assert.equal(regionCodeToFlagEmoji(''), null)
assert.equal(regionCodeToFlagEmoji(null), null)
assert.equal(regionCodeToFlagEmoji(undefined), null)

// 2. formatRegionBadge prepends flag when derivable, gracefully degrades to plain text
assert.equal(formatRegionBadge('CN-Mainland'), '🇨🇳 CN-Mainland')
assert.equal(formatRegionBadge('US'), '🇺🇸 US')
assert.equal(formatRegionBadge('EU'), '🇪🇺 EU')
assert.equal(formatRegionBadge('CUSTOM'), 'CUSTOM')
assert.equal(formatRegionBadge('invalid'), 'invalid')

// 3. buildReferenceQuotes: missing / unloaded prototype -> silent empty list (zero reference lock)
assert.deepEqual(buildReferenceQuotes(null), [])
assert.deepEqual(buildReferenceQuotes(undefined), [])
assert.deepEqual(buildReferenceQuotes({ has_economics: false }), [])

// 4. buildReferenceQuotes: multi-region regional_economics_summary with excludeRegion
{
  const multiSummary = {
    has_economics: true,
    supported_regions: ['CN-Mainland', 'US', 'EU'],
    regional_economics_summary: {
      'CN-Mainland': {
        currency: 'CNY',
        quote_region: 'CN-Mainland',
        price_basis: 'tax_inclusive',
        construction: [
          {
            id: 'equipment',
            linear: [{ property: 'rated_kw', unit_cost: { value: '3200', unit: 'CNY/kW' } }],
          },
        ],
        maintenance: [
          { id: 'routine_om', kind: 'annual_constant', unit_cost: { value: '45', unit: 'CNY/kW/a' } },
        ],
        energy_tariffs: [],
      },
      US: {
        currency: 'USD',
        quote_region: 'US',
        price_basis: 'tax_exclusive',
        construction: [
          {
            id: 'equipment',
            fixed: { value: '5000', unit: 'USD' },
            linear: [{ property: 'rated_kw', unit_cost: { value: '900', unit: 'USD/kW' } }],
          },
        ],
        maintenance: [],
        energy_tariffs: [],
      },
      EU: {
        currency: 'EUR',
        quote_region: 'EU',
        price_basis: 'tax_exclusive',
        construction: [],
        maintenance: [],
        energy_tariffs: [
          {
            interface: 'electricity_export',
            direction: 'sale',
            pricing_kind: 'constant',
            value: { value: '0.08', unit: 'EUR/kWh' },
          },
        ],
      },
    },
  }

  const allQuotes = buildReferenceQuotes(multiSummary, null)
  assert.equal(allQuotes.length, 3)
  assert.deepEqual(allQuotes.map((q) => q.regionCode), ['CN-Mainland', 'US', 'EU'])
  assert.equal(allQuotes[0].currency, 'CNY')
  assert.equal(allQuotes[0].priceBasis, 'tax_inclusive')
  assert.equal(allQuotes[0].rows.length, 2)
  assert.equal(allQuotes[1].rows.length, 2)
  assert.equal(allQuotes[2].rows[0].label, 'electricity_export (sale)')

  const exclUs = buildReferenceQuotes(multiSummary, 'US')
  assert.deepEqual(exclUs.map((q) => q.regionCode), ['CN-Mainland', 'EU'])
}

// 5. buildReferenceQuotes: single-block economics_summary (including unknown quote_region)
{
  const singleSummary = {
    has_economics: true,
    supported_regions: ['CN-Mainland'],
    economics_summary: {
      currency: 'CNY',
      quote_region: 'CN-Mainland',
      price_basis: 'tax_inclusive',
      construction: [{ id: 'capex', fixed: { value: '10000', unit: 'CNY' } }],
      maintenance: [],
      energy_tariffs: [],
    },
  }
  assert.equal(buildReferenceQuotes(singleSummary, 'US').length, 1)
  assert.deepEqual(buildReferenceQuotes(singleSummary, 'CN-Mainland'), [])
  assert.equal(buildReferenceQuotes(singleSummary, null).length, 1)

  const unknownRegionSummary = {
    has_economics: true,
    supported_regions: [],
    economics_summary: {
      currency: 'CNY',
      quote_region: null,
      price_basis: null,
      construction: [{ id: 'capex', fixed: { value: '8000', unit: 'CNY' } }],
    },
  }
  const refs = buildReferenceQuotes(unknownRegionSummary, 'CN-Mainland')
  assert.equal(refs.length, 1)
  assert.equal(refs[0].regionCode, null)
}

// 6. buildReferenceQuotes: non-constant TOU tariff-only preset still renders reference quote
{
  const touOnlySummary = {
    has_economics: true,
    supported_regions: ['CN-Mainland'],
    economics_summary: {
      currency: 'CNY',
      quote_region: 'CN-Mainland',
      price_basis: 'tax_inclusive',
      construction: [],
      maintenance: [],
      energy_tariffs: [
        {
          interface: 'electricity_import',
          direction: 'purchase',
          pricing_kind: 'time_series',
          has_max_capacity_charge: true,
        },
      ],
    },
  }
  const touRefs = buildReferenceQuotes(touOnlySummary, 'US')
  assert.equal(touRefs.length, 1)
  assert.ok(touRefs[0].rows.length > 0)
}

// 7. ISO currency display in formatMoney (CNY vs JPY never collide on ¥)
for (const code of ['CNY', 'USD', 'EUR', 'JPY', 'GBP']) {
  const formatted = formatMoney(1234.5, code)
  assert.ok(formatted.startsWith(`${code} `), `Expected ISO prefix ${code}, got ${formatted}`)
}
assert.notEqual(formatMoney(1000, 'CNY'), formatMoney(1000, 'JPY'))

// 8. Unit currency prefix normalization (single-source shared/units.ts)
assert.deepEqual([...SUPPORTED_CURRENCIES], ['CNY', 'USD', 'EUR', 'JPY', 'GBP'])
assert.equal(normalizeCurrencyUnitHead('元/kWh'), 'CNY')
assert.equal(normalizeCurrencyUnitHead('人民币/MJ'), 'CNY')
assert.equal(normalizeCurrencyUnitHead('美元/kW'), 'USD')
assert.equal(normalizeCurrencyUnitHead('欧元/MWh'), 'EUR')
assert.equal(normalizeCurrencyUnitHead('日元/kWh'), 'JPY')
assert.equal(normalizeCurrencyUnitHead('英镑/kW/a'), 'GBP')
assert.equal(normalizeCurrencyUnitHead('usd/kWh'), 'USD')
assert.equal(normalizeCurrencyUnitHead('CNY'), 'CNY')
assert.equal(normalizeCurrencyUnitHead(''), null)
assert.equal(normalizeCurrencyUnitHead(null), null)

// 9. Single-source resolution steps per day & horizon step computation (with leap years)
assert.equal(stepsPerDayForResolution('15min'), 96)
assert.equal(stepsPerDayForResolution('30min'), 48)
assert.equal(stepsPerDayForResolution('1h'), 24)
assert.equal(stepsPerDayForResolution(null), 24)
assert.equal(
  computeProjectHorizonSteps({ resolution: '1h', start_year: 2026, operation_years: 1 }),
  365 * 24,
)
assert.equal(
  computeProjectHorizonSteps({ resolution: '15min', start_year: 2028, operation_years: 1 }),
  366 * 96,
)
assert.equal(
  computeProjectHorizonSteps({ resolution: '30min', start_year: 2027, operation_years: 2 }),
  (365 + 366) * 48,
)
assert.equal(computeProjectHorizonSteps(null), null)

console.log('quote_localization.test.mjs passed')
