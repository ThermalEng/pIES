/**
 * 1.8.0-S4 Results 契约渲染与图表映射单测（单包 React SSR）：
 * 覆盖 monthly_demand(instance_id/interface_id)、monthly_tiered_bills、salvage_recoveries、
 * tax_cash.vat_categories、tax_cash.income(无 rule)、tax_cash.depreciation(string base_from)、
 * tax_cash.derived(surtax_id)、cost_items(tax_category + interface_id + output_tax/net_revenue)。
 */

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
globalThis.require = createRequire(import.meta.url)

const { createElement } = await import('react')
const { renderToStaticMarkup } = await import('react-dom/server')
const { I18nProvider } = await import('../src/i18n/index.ts')
const {
  buildMonthlyDemandChartData,
  buildMonthlyTieredChartData,
  buildIncomeTaxChartData,
  buildDepreciationChartData,
  buildCostItemChartGroups,
  parseResultNavigation,
  FinancialRelations,
  FinancialTransactions,
  FinancialTabView,
  ResultDetailView,
} = await import('../src/features/results/index.ts')

const fin180 = {
  status: 'evaluated',
  perspective: 'project',
  evaluation_years: 1,
  construction_period: 0,
  operation_years: 1,
  currency: 'CNY',
  price_basis: 'tax_inclusive',
  base_year: 2026,
  discount_rate: 0.08,
  construction_total: '4520',
  construction_total_unit: 'CNY',
  annual_fixed_om: '106',
  payments_applied: [{ t: 0, ratio: '1', amount: '4520' }],
  salvage_recoveries: [
    { asset_id: 'construction:gen:equip', instance_id: 'gen', component: 'construction', item_id: 'equip', t: 1, amount: '3000' },
  ],
  net_cashflows: [],
  construction_units: [],
  cost_items: [
    {
      instance_id: 'grid',
      component: 'energy_purchase',
      item_id: null,
      interface_id: 'import_e',
      tax_category: 'op_elec',
      axis: 'tax_month',
      period: 1,
      raw: '565',
      gross: '565',
      deductible_input: '65',
      output_tax: '0',
      net_basis: '500',
      net_revenue: '0',
      unit: 'CNY',
    },
  ],
  amounts: [],
  cash_movements: [
    {
      id: 'emc_buy',
      axis: 'tax_month',
      period: 1,
      direction: 'outflow',
      tax_category: 'op_elec',
      raw: '113',
      gross: '113',
      deductible_input: '13',
      net_basis: '100',
      output_tax: '0',
      net_revenue: '0',
      payments: [{ at: { kind: 'tax_month', month: 1 }, ratio: '1', amount: '113' }],
      end_unpaid: '0',
    },
  ],
  assets: [
    {
      id: 'construction:gen:equip',
      tax_category: 'cap_gen',
      basis: '4000',
      capitalized_at: { kind: 'financial_year', year: 0 },
      available_from: 1,
      book_values: [{ year: 1, value: '3000' }],
    },
  ],
  annual_operation: [
    { financial_year: 1, energy_net: '-565', variable_om: '0', fixed_om: '106', maintenance: '0', demand_charge: '330', net: '-1001' },
  ],
  monthly_demand: [
    {
      instance_id: 'grid',
      interface_id: 'import_e',
      calendar_year: 2026,
      calendar_month: 1,
      financial_year: 1,
      peak_power: '10',
      peak_unit: 'kW',
      rate: { value: '33', unit: 'CNY/kW' },
      charge: '330',
    },
  ],
  monthly_tiered_bills: [
    {
      instance_id: 'grid',
      interface_id: 'import_e',
      direction: 'purchase',
      calendar_year: 2026,
      calendar_month: 1,
      financial_year: 1,
      total_quantity: '6000',
      quantity_unit: 'kWh',
      tiers: [
        { tier_index: 0, quantity: '5000', rate: { value: '0.5', unit: 'CNY/kWh' }, charge: '2500' },
        { tier_index: 1, quantity: '1000', rate: { value: '0.9', unit: 'CNY/kWh' }, charge: '900' },
      ],
      total_charge: '3400',
    },
  ],
  tax_cash: {
    vat: [{ pool: 'vat_main', month: 1, output_tax: '0', deductible_input: '65', paid: '0', refund_claimed: '0', refund_arrived: '0', carry: '65', receivable: '0' }],
    vat_categories: [{ tax_category: 'op_elec', pool: 'vat_main', month: 1, output_tax: '0', deductible_input: '65' }],
    refunds: [],
    income: [{ year: 1, taxable_base: '1000', loss_used: '0', loss_generated: '0', loss_expired: '0', assessed: '250' }],
    depreciation: [{ tax_category: 'cap_gen', base_from: 'construction:gen:equip', year: 1, amount: '1000' }],
    loss_balances: [{ vintage_id: 'v1', year: 1, last_usable_year: 6, amount: '0' }],
    derived: [{ surtax_id: 'urban_tax', axis: 'tax_month', period: 1, assessed: '10', payment_period: 1, paid: '10' }],
  },
  annual_net_flows: ['-4520', '2000'],
  comparison: { mode: 'absolute' },
  evaluation: {
    rows: [
      { year: 0, net: '-4520', discounted: '-4520', cumulative: '-4520', cumulative_discounted: '-4520' },
      { year: 1, net: '2000', discounted: '1851.85', cumulative: '-2520', cumulative_discounted: '-2668.15' },
    ],
    npv: '-2668.15',
    npv_unit: 'CNY',
    irr: null,
    irr_status: 'no_real_root',
    static_payback: null,
    static_status: 'not_recovered',
    dynamic_payback: null,
    dynamic_status: 'not_recovered',
  },
}

// Chart mappers
const dem = buildMonthlyDemandChartData(fin180)
assert.deepEqual(dem.billingIds, ['grid.import_e'])
assert.equal(dem.peakSeries[0].values[0], 10)

const tiered = buildMonthlyTieredChartData(fin180)
assert.deepEqual(tiered.meterKeys, ['grid.import_e'])
assert.equal(tiered.quantitySeries[0].values[0], 6000)
assert.equal(tiered.chargeSeries[0].values[0], 3400)

const incChart = buildIncomeTaxChartData(fin180)
assert.deepEqual(incChart.categories, ['y=1'])
assert.deepEqual(incChart.series.map((s) => s.key), ['taxable_base', 'loss_used', 'assessed'])
assert.equal(incChart.series.find((s) => s.key === 'assessed').values[0], 250)

const depChart = buildDepreciationChartData(fin180)
assert.equal(depChart.series[0].label, 'cap_gen:construction:gen:equip')
assert.equal(depChart.series[0].values[0], 1000)

const costGrps = buildCostItemChartGroups(fin180.cost_items)
assert.equal(costGrps[0].categories[0], 'grid.import_e(1)')

// Navigation detail=tiered
assert.deepEqual(parseResultNavigation(new URLSearchParams('?detail=tiered')), {
  tab: 'tax',
  detail: 'tiered',
})

// SSR render of 1.8.0 FinancialRelations, FinancialTransactions, FinancialTabView, ResultDetailView(tiered)
const relHtml = renderToStaticMarkup(
  createElement(I18nProvider, null, createElement(FinancialRelations, { costItems: fin180.cost_items, amounts: [] })),
)
assert.ok(relHtml.includes('op_elec / energy_purchase / import_e'))

const txHtml = renderToStaticMarkup(
  createElement(I18nProvider, null, createElement(FinancialTransactions, { fin: fin180 })),
)
assert.ok(txHtml.includes('op_elec'))
assert.ok(txHtml.includes('urban_tax'))

const finTabHtml = renderToStaticMarkup(
  createElement(I18nProvider, null, createElement(FinancialTabView, {
    fin: fin180,
    finAbsence: null,
    outcome: 'normal_completion',
    metrics: null,
    currency: 'CNY',
    onOpenDetail: () => {},
  })),
)
assert.ok(finTabHtml.includes('construction:gen:equip'))
assert.ok(finTabHtml.includes('3,000.00'))

const tieredDetailHtml = renderToStaticMarkup(
  createElement(I18nProvider, null, createElement(ResultDetailView, {
    detail: 'tiered',
    parentTab: 'tax',
    parentTabLabel: 'Tax',
    fin: fin180,
    hourly: null,
    hourlyLoading: false,
    hourlyJump: '',
    onHourlyJumpChange: () => {},
    onRetryHourly: () => {},
    onBack: () => {},
  })),
)
assert.ok(tieredDetailHtml.includes('grid.import_e (purchase)'))
assert.ok(tieredDetailHtml.includes('3400 CNY'))

const incomeDetailHtml = renderToStaticMarkup(
  createElement(I18nProvider, null, createElement(ResultDetailView, {
    detail: 'income',
    parentTab: 'tax',
    parentTabLabel: 'Tax',
    fin: fin180,
    hourly: null,
    hourlyLoading: false,
    hourlyJump: '',
    onHourlyJumpChange: () => {},
    onRetryHourly: () => {},
    onBack: () => {},
  })),
)
assert.ok(incomeDetailHtml.includes('250'))
assert.ok(!incomeDetailHtml.includes('ies.result.fin_tax_tax'))

console.log('1.8.0 results mappers and SSR views passed')
