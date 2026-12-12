// D3 税务主链地区画像(1.8.0 ies.finance-profile@1.0.0 合成税则, 显式科目/抵扣池/退税)。
//
// 场景: 光伏余电上网(grid1.electricity_export, op_elec) + 外购热(boiler1.heat_out, op_heat) +
// 光伏初建(cap_equip) + 日常运维(op_maint) + 第2年可抵扣大修(op_overhaul_deduct) +
// 第3年不可抵扣大修(op_overhaul_nondeduct)。
// 金额口径: 不含税(price_basis: tax_exclusive), 已声明税率部分的实际收付款按价税合计(×(1+税率))。
const taxProfileTemplate = {
  schema: 'ies.finance-profile',
  schema_version: '1.0.0',
  profile: {
    base_year: 2025,
    currency: 'CNY',
    id: 'cn-pv-tax-e2e',
    price_basis: 'tax_exclusive',
    region: '合成税务验收区',
  },
  credit_pools: {
    main_pool: {
      opening_credit: { unit: 'CNY', value: '0' },
      receivable_policy: 'end_receivable',
      refunds: [
        { amount: { unit: 'CNY', value: '500' }, arrival_period: 16, period: 14 },
        { amount: { unit: 'CNY', value: '1500' }, arrival_period: 40, period: 20 },
      ],
    },
  },
  tax_categories: {
    cap_equip: {
      kind: 'capital',
      display_name: '光伏设备购置',
      vat_rate: { unit: '1', value: '0.13' },
      deductible_ratio: { unit: '1', value: '1' },
      credit_pool: 'main_pool',
      depreciation: {
        method: 'straight_line',
        life_years: 20,
        residual_ratio: { unit: '1', value: '0' },
        salvage_recovery: false,
      },
    },
    op_elec: {
      kind: 'operating',
      display_name: '电力购售',
      vat_rate: { unit: '1', value: '0.13' },
      deductible_ratio: { unit: '1', value: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
    },
    op_heat: {
      kind: 'operating',
      display_name: '热力购售',
      vat_rate: { unit: '1', value: '0.13' },
      deductible_ratio: { unit: '1', value: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
    },
    op_maint: {
      kind: 'operating',
      display_name: '日常运维服务',
      vat_rate: { unit: '1', value: '0.06' },
      deductible_ratio: { unit: '1', value: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
    },
    op_overhaul_deduct: {
      kind: 'operating',
      display_name: '可抵扣大修维护',
      vat_rate: { unit: '1', value: '0.13' },
      deductible_ratio: { unit: '1', value: '1' },
      credit_pool: 'main_pool',
      cit_included: true,
    },
    op_overhaul_nondeduct: {
      kind: 'operating',
      display_name: '不可抵扣大修维护',
      vat_rate: { unit: '1', value: '0' },
      deductible_ratio: { unit: '1', value: '1' },
      credit_pool: null,
      cit_included: false,
    },
  },
  surtaxes: {},
  income_tax: {
    enabled: true,
    rate: { unit: '1', value: '0.25' },
    loss_carryforward_years: 5,
    opening_losses: [],
  },
  net_cashflows: {},
  amounts: {},
  cash_movements: {},
  assets: {},
}

export function taxProfile(profileId: string) {
  return {
    ...JSON.parse(JSON.stringify(taxProfileTemplate)) as typeof taxProfileTemplate,
    profile: { ...taxProfileTemplate.profile, id: profileId },
  }
}
