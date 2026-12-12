/**
 * 计算配置 feature 公开入口(页面组合真正需要的请求与纯映射)。
 */

export { getCalcConfig, getDeploymentDefaults, getStageCatalog, saveCalcConfig, getPlanningConfig, savePlanningConfig } from './api'
export { configFromServer, deploymentDefaultsFromServer, extractSchemaFields, coerceSchemaFieldValue, addPredictionEntry } from './mappers'
export { EMPTY_PLANNING, planningDraftToYaml, planningFromYaml, planningToYaml } from './planningDocument'
export {
  KNOWN_CALC_CONFIG_KEYS,
  calcConfigDraftFromBody,
  calcConfigFromYaml,
  calcConfigToYaml,
  emptyCalcConfigDraft,
} from './calcConfigDocument'
export type { CalcConfigFormDraft, CalcConfigYamlParseResult } from './calcConfigDocument'
export type { ConfigEnvelopeDto, DeploymentDefaultsDto, PlanningConfigBody, PlanningConfigEnvelopeDto, PlanningConstraintDto, PlanningVariableDto, StageCatalogDto, StageCatalogEntryDto } from './contracts'
export type { SchemaFieldSpec, StructuredSchemaFieldSpec, PredictionEntry } from './mappers'
