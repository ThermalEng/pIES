/**
 * 财务配置 feature 公开入口(页面组合真正需要的请求与纯映射)。
 */

export { parseYamlOrJsonObject, serializeFinanceYaml } from './document'
export {
  applyFinanceTemplate,
  deleteFinanceOverrides,
  getEffectiveFinance,
  getFinanceOverrides,
  getProjectFinanceProfile,
  listFinanceProfiles,
  listFinanceTemplates,
  registerFinanceProfile,
  saveFinanceOverrides,
  setProjectFinanceProfile,
} from './api'
export { mapProfileRowsToOptions } from './mappers'
export type { FinanceProfileOption } from './mappers'
export {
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
} from './taxRouting'
export type {
  DefaultTaxCategories,
  InvalidTaxCategoryIssue,
  InvalidTaxCategoryReason,
  ResolvedTaxCategory,
  TaxCategoryOption,
  TaxCategoryUsage,
  TaxRoutingQuery,
} from './taxRouting'
export type {
  EffectiveFinanceEnvelopeDto,
  FinanceOverridesEnvelopeDto,
  FinanceProfileEnvelopeDto,
  FinanceProfileListDto,
  FinanceProfileRowDto,
  FinanceTemplateCatalogDto,
  RegionFinanceTemplateDto,
  RegionInfoDto,
  SaveOverridesEnvelopeDto,
  SetProjectProfileDto,
} from './contracts'
