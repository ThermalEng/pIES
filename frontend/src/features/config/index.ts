/**
 * 计算配置 feature 公开入口(页面组合真正需要的请求与纯映射)。
 */

export { getCalcConfig, getDeploymentDefaults, getStageCatalog, saveCalcConfig, getPlanningConfig, savePlanningConfig } from './api'
export { configFromServer, deploymentDefaultsFromServer, extractSchemaFields, coerceSchemaFieldValue } from './mappers'
export { EMPTY_PLANNING, planningDraftToYaml, planningFromYaml, planningToYaml } from './planningDocument'
export {
  KNOWN_CALC_CONFIG_KEYS,
  calcConfigDraftFromBody,
  calcConfigFromYaml,
  calcConfigToYaml,
  emptyCalcConfigDraft,
} from './calcConfigDocument'
export {
  PluginIndicatorsPreview,
  PluginParameterFields,
  PluginParameterPresetsBar,
} from './PluginParameterEditor'
export type { ProjectBindingContext } from './PluginParameterEditor'
export {
  COMPUTATION_ALLOWED_SERIES_MODES,
  buildDefaultStructuredItem,
  collectComputationDataColumnOptions,
  collectFactorColumnOptions,
  collectProjectDeviceOptions,
  collectProjectPortOptions,
  collectUsedProjectKeysAtPath,
  copyFactorPresetValue,
  copyParameterPresetValues,
  decodeDatasetColumnKey,
  decodeProjectRefValue,
  deviceAssemblyRef,
  encodeDatasetColumnKey,
  encodeProjectRefValue,
  hasBindingAnnotation,
  partitionFactorPresetsForPort,
  readComputationDataReference,
  readFactorReference,
  readProjectReference,
  resolveBoundPortInfo,
  resolveSchemaNode,
} from './parameterBindings'
export type {
  BoundPortInfo,
  ComputationDataReferenceConstraint,
  FactorReferenceConstraint,
  ProjectDeviceOption,
  ProjectPortOption,
  ProjectReferenceConstraint,
} from './parameterBindings'
export {
  PROBLEM_TYPE_SUBSUMED_BY,
  assessGeneratorSolverPair,
  formatProblemTypeLabel,
  isGeneratorMathModel,
  isSolverMathModel,
  problemTypeSupported,
} from './mathModelCompatibility'
export type { GeneratorSolverPairAssessment } from './mathModelCompatibility'
export type { CalcConfigFormDraft, CalcConfigYamlParseResult } from './calcConfigDocument'
export type {
  ConfigEnvelopeDto,
  DeploymentDefaultsDto,
  GeneratorMathModelDto,
  PlanningConfigBody,
  PlanningConfigEnvelopeDto,
  PlanningConstraintDto,
  PlanningPeriodFactorDto,
  PlanningPeriodReferenceDto,
  PlanningPeriodScope,
  PlanningVariableDto,
  PluginFactorPresetDto,
  PluginIndicatorDto,
  PluginMathModelDto,
  PluginParameterPresetDto,
  SolverMathModelDto,
  StageCatalogDto,
  StageCatalogEntryDto,
} from './contracts'
export type { SchemaFieldSpec, StructuredSchemaFieldSpec } from './mappers'
