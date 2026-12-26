/**
 * Slice 2 财税科目适用域过滤、默认税目路由与切换预设待确认清单单元测试。
 *
 * 运行入口（Docker，与 CI 一致）：
 *   bash .github/ci/test-frontend-logic.sh tax_routing.test.mjs
 */

import assert from 'node:assert/strict'
import {
  applyCategoryMappingsToEconomics,
  filterConstructionTaxCategories,
  filterEnergyTaxCategories,
  filterMaintenanceTaxCategories,
  findInvalidDeviceTaxCategories,
  formatTaxCategorySummary,
  invalidTaxReasonText,
  isPurchaseOnlyCategory,
  localizeTaxCategoryDisplayName,
  parseDefaultTaxCategories,
  parseTaxCategoryOptions,
  resolveDefaultTaxCategory,
} from '../src/features/finance/taxRouting.ts'

const effectiveSample = {
  tax_categories: {
    power_trade: {
      kind: 'operating',
      display_name: '电力购售交易',
      vat_rate: { value: '0.13', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
      usage: 'energy',
      carriers: ['electricity'],
    },
    gas_trade: {
      kind: 'operating',
      display_name: '燃气购售',
      vat_rate: { value: '0.09', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
      usage: 'energy',
      carriers: ['gas', 'heat'],
    },
    power_sale_rc: {
      kind: 'operating',
      display_name: '电力外售零税率',
      vat_rate: { value: '0', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: null,
      cit_included: true,
      usage: 'energy',
      carriers: ['electricity'],
    },
    us_sales_tax: {
      kind: 'operating',
      display_name: '州销售税（纯采购）',
      vat_rate: { value: '0.07', unit: '1' },
      deductible_ratio: { value: '0', unit: '1' },
      credit_pool: null,
      cit_included: true,
      usage: 'general',
    },
    om_service: {
      kind: 'operating',
      display_name: '日常运维服务',
      vat_rate: { value: '0.06', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
      usage: 'maintenance',
    },
    equip_10y: {
      kind: 'capital',
      display_name: '机电设备（10年）',
      vat_rate: { value: '0.13', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'main_pool',
      depreciation: { method: 'straight_line', life_years: 10 },
    },
    overhaul_5y: {
      kind: 'capital',
      display_name: '大修换件（MACRS）',
      vat_rate: { value: '0.13', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'main_pool',
      depreciation: { method: 'schedule', life_years: 5 },
    },
  },
  default_tax_categories: {
    energy_default: 'us_sales_tax',
    energy_by_carrier: { electricity: 'power_trade', gas: 'gas_trade' },
    energy_sale_by_carrier: { electricity: 'power_sale_rc' },
    maintenance: 'om_service',
    overhaul: 'overhaul_5y',
    construction: 'equip_10y',
  },
}

// 1. Parsing categories & default routes
const cats = parseTaxCategoryOptions(effectiveSample)
const defaults = parseDefaultTaxCategories(effectiveSample)
assert.equal(cats.length, 7)
assert.equal(cats.find((c) => c.id === 'power_trade')?.usage, 'energy')
assert.deepEqual(cats.find((c) => c.id === 'power_trade')?.carriers, ['electricity'])
assert.equal(cats.find((c) => c.id === 'equip_10y')?.usage, undefined)
assert.equal(isPurchaseOnlyCategory(cats.find((c) => c.id === 'us_sales_tax')), true)
assert.equal(isPurchaseOnlyCategory(cats.find((c) => c.id === 'power_sale_rc')), false)
assert.equal(isPurchaseOnlyCategory(cats.find((c) => c.id === 'power_trade')), false)
assert.deepEqual(parseDefaultTaxCategories(null), {})
assert.deepEqual(parseDefaultTaxCategories({}), {})

// 2. Filtering by usage, carrier, and purchase-only exclusion on sale
{
  const elecBuy = filterEnergyTaxCategories(cats, 'purchase', 'electricity').map((c) => c.id)
  assert.deepEqual(elecBuy, ['power_trade', 'power_sale_rc', 'us_sales_tax'])

  const elecSale = filterEnergyTaxCategories(cats, 'sale', 'electricity').map((c) => c.id)
  assert.deepEqual(elecSale, ['power_trade', 'power_sale_rc'])
  assert.ok(!elecSale.includes('us_sales_tax'), 'sale must exclude purchase-only category')
  assert.ok(!elecSale.includes('om_service'), 'energy must exclude maintenance usage')
  assert.ok(!elecSale.includes('gas_trade'), 'electricity must exclude gas-only category')

  const maintConst = filterMaintenanceTaxCategories(cats, 'annual_constant').map((c) => c.id)
  assert.deepEqual(maintConst, ['us_sales_tax', 'om_service'])

  const maintOverhaul = filterMaintenanceTaxCategories(cats, 'annual_series').map((c) => c.id)
  assert.deepEqual(maintOverhaul, ['us_sales_tax', 'om_service', 'equip_10y', 'overhaul_5y'])

  const cons = filterConstructionTaxCategories(cats).map((c) => c.id)
  assert.deepEqual(cons, ['equip_10y', 'overhaul_5y'])
}

// 3. Direction-aware default routing
{
  const buyElec = resolveDefaultTaxCategory(cats, defaults, {
    role: 'energy',
    direction: 'purchase',
    carrier: 'electricity',
  })
  assert.equal(buyElec.source, 'route')
  assert.equal(buyElec.categoryId, 'power_trade')

  const saleElec = resolveDefaultTaxCategory(cats, defaults, {
    role: 'energy',
    direction: 'sale',
    carrier: 'electricity',
  })
  assert.equal(saleElec.source, 'route')
  assert.equal(saleElec.categoryId, 'power_sale_rc')

  // Sale falls back to energy_by_carrier when energy_sale_by_carrier is absent for gas
  const saleGas = resolveDefaultTaxCategory(cats, defaults, {
    role: 'energy',
    direction: 'sale',
    carrier: 'gas',
  })
  assert.equal(saleGas.source, 'route')
  assert.equal(saleGas.categoryId, 'gas_trade')

  // Sale ignores purchase-only energy_default on unmapped carrier (hydrogen -> no valid candidates)
  const saleH2 = resolveDefaultTaxCategory(cats, defaults, {
    role: 'energy',
    direction: 'sale',
    carrier: 'hydrogen',
  })
  assert.equal(saleH2.source, 'manual')
  assert.equal(saleH2.categoryId, '')
  assert.equal(saleH2.candidates.length, 0)

  // Purchase uses energy_default (us_sales_tax) for unmapped carrier
  const buyH2 = resolveDefaultTaxCategory(cats, defaults, {
    role: 'energy',
    direction: 'purchase',
    carrier: 'hydrogen',
  })
  assert.equal(buyH2.source, 'route')
  assert.equal(buyH2.categoryId, 'us_sales_tax')
}

// 4. Overhaul: explicit route -> single unique candidate -> manual (NO fallback to maintenance/construction)
{
  const explicitOverhaul = resolveDefaultTaxCategory(cats, defaults, { role: 'overhaul' })
  assert.equal(explicitOverhaul.source, 'route')
  assert.equal(explicitOverhaul.categoryId, 'overhaul_5y')

  const noOverhaulRoute = { ...defaults, overhaul: undefined }
  const ambiguousOverhaul = resolveDefaultTaxCategory(cats, noOverhaulRoute, { role: 'overhaul' })
  assert.equal(ambiguousOverhaul.source, 'manual')
  assert.equal(ambiguousOverhaul.categoryId, '')
  assert.ok(ambiguousOverhaul.candidates.length > 1)

  const singleCandidateCats = parseTaxCategoryOptions({
    tax_categories: {
      op_only: {
        kind: 'operating',
        display_name: '唯一运维',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
    },
  })
  const uniqueOverhaul = resolveDefaultTaxCategory(singleCandidateCats, {}, { role: 'overhaul' })
  assert.equal(uniqueOverhaul.source, 'single_candidate')
  assert.equal(uniqueOverhaul.categoryId, 'op_only')
}

// 5. Legacy profile without default_tax_categories: never guesses candidates[0] when >1 candidates
{
  const legacyMulti = parseTaxCategoryOptions({
    tax_categories: {
      cap_a: { kind: 'capital', display_name: '设备A', vat_rate: { value: '0.13', unit: '1' }, credit_pool: 'p' },
      cap_b: { kind: 'capital', display_name: '建筑B', vat_rate: { value: '0.09', unit: '1' }, credit_pool: 'p' },
    },
  })
  const res = resolveDefaultTaxCategory(legacyMulti, {}, { role: 'construction' })
  assert.equal(res.source, 'manual')
  assert.equal(res.categoryId, '')
  assert.equal(res.candidates.length, 2)
}

// 6. Summary formatting (handles float-precision edges like 0.07 & 0.14)
{
  assert.equal(formatTaxCategorySummary(cats.find((c) => c.id === 'us_sales_tax'), true), '税率 7%')
  assert.equal(formatTaxCategorySummary(cats.find((c) => c.id === 'power_sale_rc'), true), '税率 0%')
  assert.equal(formatTaxCategorySummary(cats.find((c) => c.id === 'us_sales_tax'), false), '7% tax rate')
  assert.equal(formatTaxCategorySummary(cats.find((c) => c.id === 'power_sale_rc'), false), '0% tax rate')
  assert.equal(
    formatTaxCategorySummary(cats.find((c) => c.id === 'equip_10y'), true),
    '税率 13% · 10年直线折旧',
  )
  assert.equal(
    formatTaxCategorySummary(cats.find((c) => c.id === 'overhaul_5y'), false),
    '13% tax rate · schedule depr.',
  )
}

// 6b. I1 / R2 bilingual rate-free built-in tax category names without overwriting custom names
{
  const tax_categories = { energy_purchase_tax: { display_name: '能源采购销售税 (7%)', vat_rate: { value: '0.06', unit: '1' } } }
  for (const profile_id of ['tpl.us_commercial_macrs.usd', 'tpl.us_commercial_macrs.v2.usd']) {
    const [builtIn] = parseTaxCategoryOptions({ profile_id, tax_categories })
    assert.equal(builtIn.profileId, profile_id)
    const enName = localizeTaxCategoryDisplayName(builtIn.id, builtIn.displayName, 'en', builtIn.profileId)
    const zhName = localizeTaxCategoryDisplayName(builtIn.id, builtIn.displayName, 'zh', builtIn.profileId)
    assert.equal(enName, 'Energy Purchase Sales Tax')
    assert.equal(zhName, '能源采购销售税')
    // R2: overriding rate 7% -> 6% never shows conflicting 7% in display name alongside 6% summary
    assert.ok(!enName.includes('7%') && !zhName.includes('7%'))
    assert.equal(formatTaxCategorySummary(builtIn, false), '6% tax rate')
    assert.equal(formatTaxCategorySummary(builtIn, true), '税率 6%')
  }
  for (const profile_id of [
    undefined, 'company.policy', 'tpl.cn_general_industrial.cny', 'tpl.us_commercial_macrs.v2.usd.copy',
  ]) {
    const [other] = parseTaxCategoryOptions({ profile_id, tax_categories })
    for (const locale of ['en', 'zh']) {
      assert.equal(
        localizeTaxCategoryDisplayName(other.id, other.displayName, locale, other.profileId),
        '能源采购销售税 (7%)',
      )
    }
  }
  assert.equal(
    localizeTaxCategoryDisplayName('energy_purchase_tax', '能源采购销售税 (7%)', 'en', 'tpl.us_commercial_macrs.usd'),
    'Energy Purchase Sales Tax',
  )
  assert.equal(
    localizeTaxCategoryDisplayName('gas_heat_trade', '燃气与热力购售 (9%)', 'en', 'tpl.cn_general_industrial.cny'),
    'Gas, Heat & Cooling Trade',
  )
  assert.equal(
    localizeTaxCategoryDisplayName('gas_heat_trade', '燃气与热力购售 (9%)', 'zh', 'tpl.cn_general_industrial.v2.cny'),
    '燃气与热力购售',
  )
  assert.equal(
    localizeTaxCategoryDisplayName('energy_purchase_tax', 'My Custom Sales Tax', 'en', 'tpl.us_commercial_macrs.usd'),
    'My Custom Sales Tax',
  )
  assert.equal(
    localizeTaxCategoryDisplayName('energy_purchase_tax', '自定义销售税 (7%)', 'zh', 'tpl.us_commercial_macrs.usd'),
    '自定义销售税 (7%)',
  )
}

// 7. Pending review scan & mapping application on profile switch (never mutates prices/IDs)
{
  const devices = [
    {
      name: 'grid_1',
      ref: 'grid_1',
      display_name: '电网',
      asset_origin: 'existing',
      kind: 'existing',
      properties: {},
      interfaces: {
        elec_out: { type: 'out', carrier: 'electricity', unit: 'kW' },
        elec_in: { type: 'in', carrier: 'electricity', unit: 'kW' },
      },
      equations: {},
      predefined_interfaces: {},
      economics: {
        energy_tariffs: {
          elec_out: {
            direction: 'purchase',
            tax_category: 'old_missing',
            pricing: { kind: 'constant', value: { value: '0.65', unit: 'CNY/kWh' } },
            max_capacity_charge: {
              rate: { value: '30', unit: 'CNY/kW' },
              tax_category: 'gas_trade',
            },
          },
          elec_in: {
            direction: 'sale',
            tax_category: 'us_sales_tax',
            pricing: { kind: 'constant', value: { value: '0.40', unit: 'CNY/kWh' } },
            // omitted max_capacity_charge.tax_category inherits port tariff; should not duplicate issue
            max_capacity_charge: { rate: { value: '10', unit: 'CNY/kW' } },
          },
        },
      },
    },
    {
      name: 'bat_1',
      ref: 'bat_1',
      display_name: '储能',
      asset_origin: 'new',
      kind: 'new',
      properties: {},
      interfaces: {},
      equations: {},
      predefined_interfaces: {},
      economics: {
        construction: [
          { id: 'equipment', tax_category: 'om_service', fixed: { value: '1000', unit: 'CNY' } },
        ],
        maintenance: [
          { id: 'om_1', kind: 'annual_constant', tax_category: 'power_trade', unit_cost: { value: '50', unit: 'CNY/a' } },
          { id: 'ov_1', kind: 'annual_series', tax_category: 'power_trade', schedule: { '5': { value: '200', unit: 'CNY' } } },
        ],
      },
    },
  ]

  const issues = findInvalidDeviceTaxCategories(devices, effectiveSample, true)
  const byKey = Object.fromEntries(issues.map((i) => [i.key, i]))
  assert.equal(issues.length, 6)
  assert.equal(byKey['grid_1:tariff:elec_out'].reason, 'missing')
  assert.equal(byKey['grid_1:tariff:elec_out'].recommendedCategoryId, 'power_trade')
  assert.equal(byKey['grid_1:mcc:elec_out'].reason, 'carrier_mismatch')
  assert.equal(byKey['grid_1:mcc:elec_out'].recommendedCategoryId, 'power_trade')
  assert.equal(byKey['grid_1:tariff:elec_in'].reason, 'purchase_only_on_sale')
  assert.equal(byKey['grid_1:tariff:elec_in'].recommendedCategoryId, 'power_sale_rc')
  assert.equal(byKey['grid_1:mcc:elec_in'], undefined, 'inherited mcc must not produce duplicate issue')
  assert.equal(byKey['bat_1:cons:0'].reason, 'wrong_kind')
  assert.equal(byKey['bat_1:cons:0'].recommendedCategoryId, 'equip_10y')
  assert.equal(byKey['bat_1:maint:0'].reason, 'wrong_usage')
  assert.equal(byKey['bat_1:maint:0'].recommendedCategoryId, 'om_service')
  assert.equal(byKey['bat_1:maint:1'].reason, 'wrong_usage')
  assert.equal(byKey['bat_1:maint:1'].recommendedCategoryId, 'overhaul_5y')
  assert.equal(byKey['bat_1:maint:1'].feeLabel, '指定年大修维护 #1')
  assert.ok(invalidTaxReasonText('purchase_only_on_sale', true).length > 0)

  // Apply mappings to bat_1 without altering prices or IDs
  const updatedBat = applyCategoryMappingsToEconomics(devices[1].economics, [
    { issue: byKey['bat_1:cons:0'], categoryId: 'equip_10y' },
    { issue: byKey['bat_1:maint:0'], categoryId: 'om_service' },
    { issue: byKey['bat_1:maint:1'], categoryId: 'overhaul_5y' },
  ])
  assert.equal(updatedBat.construction[0].id, 'equipment')
  assert.deepEqual(updatedBat.construction[0].fixed, { value: '1000', unit: 'CNY' })
  assert.equal(updatedBat.construction[0].tax_category, 'equip_10y')
  assert.equal(updatedBat.maintenance[0].tax_category, 'om_service')
  assert.equal(updatedBat.maintenance[1].tax_category, 'overhaul_5y')
  // Original device economics was not mutated
  assert.equal(devices[1].economics.construction[0].tax_category, 'om_service')

  // Device with only required asset_origin='existing' (omitting optional kind) must still scan tariffs
  const existingNoKind = {
    name: 'grid_2',
    ref: 'grid_2',
    display_name: '备用电网',
    asset_origin: 'existing',
    properties: {},
    interfaces: { elec_out: { type: 'out', carrier: 'electricity', unit: 'kW' } },
    equations: {},
    predefined_interfaces: {},
    economics: {
      energy_tariffs: {
        elec_out: {
          direction: 'purchase',
          tax_category: 'old_missing',
          pricing: { kind: 'constant', value: { value: '0.5', unit: 'CNY/kWh' } },
        },
      },
    },
  }
  const noKindIssues = findInvalidDeviceTaxCategories([existingNoKind], effectiveSample, true)
  assert.equal(noKindIssues.length, 1)
  assert.equal(noKindIssues[0].key, 'grid_2:tariff:elec_out')
  assert.equal(noKindIssues[0].reason, 'missing')
}

console.log('Slice 2 taxRouting unit tests passed')
