/**
 * 计算配置 feature 前后端契约(与后端 application/configuration/calc_config.py 同形)。
 *
 * 端点(与后端 /api 路由一致):
 *   GET /api/projects/{pid}/config   最新计算配置 {calculation_config, revision}(未保存 404)
 *   PUT /api/projects/{pid}/config   保存 {calculation_config, expected_revision}(全文唯一校验)
 *
 * 配置正文本体为 12 字段 CalculationConfig(见 CalculationConfigBody, 与
 * formats/calculation-config.md 同形); 本文件只声明传输信封。
 *
 * 依赖方向: features/config/contracts → ../../types(共享领域类型);
 * mappers/api 只依赖 contracts/types/shared, 不依赖旧业务聚合层。
 */

import type { CalculationConfigBody } from '../../types'
import type { LocalizedTextValue } from '../../shared/localizedText'

/** 计算配置信封(读写共用; revision 为自有链乐观锁, 首次保存为 null 仅见于请求)。 */
export interface ConfigEnvelopeDto {
  calculation_config: CalculationConfigBody
  revision: number
}

/** 统一部署公开初值(与后端 /deployment/defaults 同形)。 */
export interface DeploymentDefaultsDto {
  calculation_defaults: { time_limit_seconds: number }
}

/** 评价器静态声明输出指标（只读透明展示，ADR-0022 G4 选项 A）。 */
export interface PluginIndicatorDto {
  id: string
  label: LocalizedTextValue
  unit: string
  description?: LocalizedTextValue
}

/** 插件内建静态参考因子预设（Copy-on-Pick 值拷贝，ADR-0022 G2）。 */
export interface PluginFactorPresetDto {
  id: string
  label: LocalizedTextValue
  carrier?: string
  value: number
  unit: string
  basis?: LocalizedTextValue
}

/** 插件内建静态参数预设（Copy-on-Pick 值拷贝，ADR-0022 G2）。 */
export interface PluginParameterPresetDto {
  id: string
  label: LocalizedTextValue
  description?: LocalizedTextValue
  values: Record<string, unknown>
}

/** 生成器数学模型能力声明（plugin-1.0.0.schema.json generator_math_model）。 */
export interface GeneratorMathModelDto {
  problem_type: string
  required_capabilities: string[]
  conditional_capabilities?: string[]
}

/** 求解器数学模型能力声明（plugin-1.0.0.schema.json solver_math_model）。 */
export interface SolverMathModelDto {
  supported_problem_types: string[]
  supported_capabilities: string[]
}

export type PluginMathModelDto = GeneratorMathModelDto | SolverMathModelDto

/** 阶段插件目录条目(GET /api/ecosystem/stage-catalog)。 */
export interface StageCatalogEntryDto {
  ref: string
  stable_id: string
  version: string
  name?: { zh_cn?: string; en_us?: string }
  description: string
  consumes: string[]
  produces: string[]
  parameters_schema: Record<string, unknown> | null
  output_contract?: Record<string, unknown> | null
  math_model?: PluginMathModelDto | null
  indicators?: PluginIndicatorDto[]
  factor_presets?: PluginFactorPresetDto[]
  parameter_presets?: PluginParameterPresetDto[]
  source: 'ecosystem'
}

/** 动态阶段目录(GET /api/ecosystem/stage-catalog)。 */
export interface StageCatalogDto {
  data_generators: StageCatalogEntryDto[]
  generators: StageCatalogEntryDto[]
  solvers: StageCatalogEntryDto[]
  evaluators: StageCatalogEntryDto[]
  algorithms: StageCatalogEntryDto[]
}


/** PlanningConfig public envelope (GET/PUT /api/projects/{pid}/planning-config).
 * Decimal bounds are transmitted as exact strings, never JS floating-point numbers.
 * A saved planning revision is valid only against its effective finance snapshot.
 */
export interface PlanningVariableDto {
  device_ref: string
  parameter: string
  lower_bound: string | null
  upper_bound: string | null
  unit: string | null
}

export interface PlanningReferenceDto {
  instance: string
  interface: string
}

/** An amount constraint selects one explicit scalar value, never current/t. */
export type PlanningAmountPeriodDto =
  | { kind: 'scalar' }
  | { kind: 'financial_year'; year: number }
  | { kind: 'tax_month'; month: number }
  | { kind: 'year_months'; year: number }
  | { kind: 'range'; axis: 'financial_year' | 'tax_month'; first: number; last: number }

export interface PlanningAmountReferenceDto {
  kind: 'amount' | 'baseline'
  id: string
  period: PlanningAmountPeriodDto
}

export type PlanningPeriodScope = 'each_operation_year' | 'each_tax_month'

export type PlanningPeriodFactorDto =
  | { kind: 'constant'; value: number; unit: string }
  | {
      kind: 'data_full'
      dataset_id?: number
      path?: string
      column?: string
      unit?: string
      content?: { object_id: string; media_type: string }
      series_meta?: { resolution: string; point_count: number; unit: string }
    }

export type PlanningPeriodReferenceDto =
  | {
      kind: 'device_flow'
      instance: string
      interface: string
      aggregation?: 'integrate' | 'sum'
      factor?: PlanningPeriodFactorDto
    }
  | {
      kind: 'device_variable'
      instance: string
      variable: string
      aggregation: 'integrate' | 'sum' | 'initial' | 'end'
      factor?: PlanningPeriodFactorDto
    }
  | {
      kind: 'system_quantity'
      block: string
      variable: string
      aggregation: 'integrate' | 'sum' | 'initial' | 'end'
      factor?: PlanningPeriodFactorDto
    }
  | {
      kind: 'device_property'
      instance: string
      property: string
    }

export interface PlanningConstraintDto {
  type: string
  expression: string
  enabled: boolean
  /** Optional period scope for period_relation (omitted = full horizon). */
  scope?: PlanningPeriodScope
  /** Local aliases preserve real ports, selected amounts, or period physical references. */
  references?: Record<
    string,
    PlanningReferenceDto | PlanningAmountReferenceDto | PlanningPeriodReferenceDto
  >
}

export interface PlanningConfigBody {
  objective: { sense: string; expression: string }
  variables: Record<string, PlanningVariableDto>
  construction_units?: Record<string, { device_ref: string; scales?: Record<string, unknown> }>
  constraints?: Record<string, PlanningConstraintDto>
}

export interface PlanningConfigEnvelopeDto {
  planning_config: PlanningConfigBody
  revision: number
}
