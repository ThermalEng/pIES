export function baseFinanceProfile(
  profileId: string,
  extraTaxCategories: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    schema: 'ies.finance-profile',
    schema_version: '1.0.0',
    profile: {
      id: profileId,
      region: 'CN-North',
      currency: 'CNY',
      base_year: 2025,
      price_basis: 'tax_inclusive',
    },
    credit_pools: {},
    tax_categories: {
      cap_equip: {
        kind: 'capital',
        display_name: '设备购置',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        depreciation: {
          method: 'straight_line',
          life_years: 15,
          residual_ratio: { value: '0', unit: '1' },
          salvage_recovery: false,
        },
      },
      op_elec: {
        kind: 'operating',
        display_name: '电力购售',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
      op_maint: {
        kind: 'operating',
        display_name: '运维服务',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
      ...extraTaxCategories,
    },
    surtaxes: {},
    income_tax: {
      enabled: false,
      rate: { value: '0.25', unit: '1' },
      loss_carryforward_years: 5,
      opening_losses: [],
    },
    net_cashflows: {},
    amounts: {},
    cash_movements: {},
    assets: {},
  }
}

/** Projects with heat trading add the corresponding operating category. */
export function financeProfile(profileId: string, extra: Record<string, unknown> = {}) {
  return baseFinanceProfile(profileId, {
    op_heat: {
      kind: 'operating',
      display_name: '热力购售',
      vat_rate: { value: '0', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: null,
      cit_included: true,
    },
    ...extra,
  })
}
