/**
 * 计算配置 feature 纯 mapper: 后端配置信封 → 前端 CalcConfig。
 *
 * 纯函数, 不访问网络、缓存或 React 状态, 不导入 HTTP 层。
 * 可信内部交接直接消费具名键: 后端在用户输入入口已唯一校验全文, 此处
 * 不补齐缺项(不伪造 ''/[]/null/0, 尤其 time_limit_seconds/options),
 * 不重复业务校验、不设信封守卫; 缺席即自然抛错可见。缺项原样透出,
 * 由编辑页显式呈现为空态。
 */

import type { CalcConfig, EngineeringSemantics } from '../../types'
import type { ConfigEnvelopeDto, DeploymentDefaultsDto } from './contracts'

/** 后端配置信封 {calculation_config, revision} → 前端 CalcConfig。 */
export function configFromServer(body: ConfigEnvelopeDto, projectId: number): CalcConfig {
  return {
    project_id: projectId,
    calculation_config: body.calculation_config,
    revision: body.revision,
  }
}

/** 部署公开初值 → DeploymentDefaultsDto。 */
export function deploymentDefaultsFromServer(body: DeploymentDefaultsDto): DeploymentDefaultsDto {
  return {
    calculation_defaults: {
      time_limit_seconds: body.calculation_defaults.time_limit_seconds,
    },
  }
}

export interface SchemaFieldSpec {
  name: string
  type: 'string' | 'number' | 'integer' | 'boolean'
  title: string
  description: string
  required: boolean
  enumValues: string[] | null
  defaultValue: unknown
  engineeringSemantics?: EngineeringSemantics
}

interface SchemaGuidance {
  path: string
  semantics: EngineeringSemantics
}

export interface StructuredSchemaFieldSpec {
  name: string
  type: 'json'
  guidance: SchemaGuidance[]
}

function isSchemaObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function collectSchemaGuidance(schema: Record<string, unknown>, path: string): SchemaGuidance[] {
  const entries: SchemaGuidance[] = []
  if (isSchemaObject(schema.engineering_semantics)) {
    entries.push({ path, semantics: schema.engineering_semantics as EngineeringSemantics })
  }
  if (isSchemaObject(schema.properties)) {
    for (const [name, child] of Object.entries(schema.properties)) {
      if (isSchemaObject(child)) entries.push(...collectSchemaGuidance(child, `${path}.${name}`))
    }
  }
  if (isSchemaObject(schema.items)) entries.push(...collectSchemaGuidance(schema.items, `${path}[]`))
  return entries
}

/** 提取顶层标量编辑字段，以及在现有 JSON 编辑器中编辑的结构化字段。 */
export function extractSchemaFields(
  schema: Record<string, unknown> | null | undefined,
): Array<SchemaFieldSpec | StructuredSchemaFieldSpec> {
  if (!schema || !isSchemaObject(schema.properties)) return []
  const requiredSet = new Set(
    Array.isArray(schema.required) ? schema.required.filter((x): x is string => typeof x === 'string') : [],
  )
  const fields: Array<SchemaFieldSpec | StructuredSchemaFieldSpec> = []
  for (const [name, spec] of Object.entries(schema.properties)) {
    if (!isSchemaObject(spec)) continue
    const rawType = spec.type
    if (rawType === 'object' || rawType === 'array' || Array.isArray(rawType)
      || isSchemaObject(spec.properties) || spec.items !== undefined) {
      fields.push({ name, type: 'json', guidance: collectSchemaGuidance(spec, name) })
      continue
    }
    const type: SchemaFieldSpec['type'] =
      rawType === 'integer' || rawType === 'number' || rawType === 'boolean' || rawType === 'string'
        ? rawType
        : 'string'
    const enumValues = Array.isArray(spec.enum) ? spec.enum.map((v) => String(v)) : null
    fields.push({
      name,
      type,
      title: typeof spec.title === 'string' && spec.title ? spec.title : name,
      description: typeof spec.description === 'string' ? spec.description : '',
      required: requiredSet.has(name),
      enumValues,
      defaultValue: spec.default,
      ...(spec.engineering_semantics ? { engineeringSemantics: spec.engineering_semantics as EngineeringSemantics } : {}),
    })
  }
  return fields
}

/** 按 Schema 字段类型将表单输入转换为 JSON 参数值；空值返回 undefined（从参数对象移除）。 */
export function coerceSchemaFieldValue(
  spec: SchemaFieldSpec,
  raw: string | boolean,
): unknown {
  if (spec.type === 'boolean') return Boolean(raw)
  const text = String(raw).trim()
  if (text === '') return undefined
  if (spec.type === 'integer') {
    const n = Number(text)
    return Number.isInteger(n) ? n : text
  }
  if (spec.type === 'number') {
    const n = Number(text)
    return Number.isFinite(n) ? n : text
  }
  return String(raw)
}

export interface PredictionEntry {
  target: {
    instance: string
    interface: string
  }
  algorithm: string
  parameters: Record<string, unknown>
}

/** 按 CalculationConfig 1.0.0 契约向 predictions[] 追加一项（target 不可重复）。 */
export function addPredictionEntry(
  existing: PredictionEntry[],
  input: { instance: string; interfaceName: string; algorithm: string },
): PredictionEntry[] {
  const instance = input.instance.trim()
  const iface = input.interfaceName.trim()
  const algorithm = input.algorithm.trim()
  if (!instance || !iface || !algorithm) return existing
  if (existing.some((item) => item?.target?.instance === instance && item?.target?.interface === iface)) {
    return existing
  }
  return [
    ...existing,
    {
      target: { instance, interface: iface },
      algorithm,
      parameters: {},
    },
  ]
}
