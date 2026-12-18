/**
 * 建模 feature 纯 mapper（1.9.0 自包含原型节点映射）。
 *
 * 全部函数为纯函数: 不访问网络、缓存或 React 状态。
 */

import type { DraftContentDeviceDto, ProjectViewResponseDto } from '../projects'
import type {
  Connection,
  Device,
  DeviceEquationsSpec,
  DeviceInterfaceSpec,
  DeviceKind,
  DevicePropertySpec,
  DraftModelSection,
} from '../../types'
import type { DraftConnectionDto, DraftDeviceDto, ValidRangeDto } from './contracts'

const DECIMAL_NUMBER_PATTERN = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/

/** 解析表单数字文本 → 有限数值。 */
export function parseFiniteNumber(text: string): number | null {
  const trimmed = text.trim()
  if (trimmed === '' || !DECIMAL_NUMBER_PATTERN.test(trimmed)) return null
  const value = Number(trimmed)
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return value
}

/** 校验数值是否落在闭区间内(null 边界表示无界)。 */
export function numberInRange(value: number, vr: { minimum: number | null; maximum: number | null } | null): boolean {
  if (!vr) return true
  if (vr.minimum !== null && value < vr.minimum) return false
  if (vr.maximum !== null && value > vr.maximum) return false
  return true
}

/** 后端 valid_range(含 null) → 前端闭区间(null 表示无该侧边界)。 */
export function validRangeFromServer(value: unknown): ValidRangeDto | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'object' || Array.isArray(value)) return null
  const rec = value as Record<string, unknown>
  const minimum = typeof rec.minimum === 'number' ? rec.minimum : null
  const maximum = typeof rec.maximum === 'number' ? rec.maximum : null
  return { minimum, maximum }
}

/** 轻量检查设备 ID 语法（格式 `<publisher>.device.<slug>` 或 `user.<ns>.device.<slug>`，完整校验由后端执行）。 */
export function isValidDeviceId(value: string): boolean {
  const parts = value.trim().split('.')
  if (parts.length === 4 && parts[0] === 'user') {
    return /^[0-9a-hjkmnpqrstvwxyz]{12}$/.test(parts[1]) && parts[2] === 'device' && /^[a-z][a-z0-9_-]{0,63}$/.test(parts[3])
  }
  if (parts.length === 3) {
    return /^[a-z][a-z0-9_-]{0,63}$/.test(parts[0]) && parts[1] === 'device' && /^[a-z][a-z0-9_-]{0,63}$/.test(parts[2])
  }
  return false
}

/** 生成合法的 1.9.0 自包含设备原型 YAML 起步骨架（不预置默认参数/价格）。 */
export function buildYamlSkeleton(): string {
  return [
    'schema: ies.device-model',
    'schema_version: 1.0.0',
    'device:',
    '  id: acme.device.custom_unit',
    '  names:',
    '    zh-CN: 自定义设备',
    '    en-US: Custom Device',
    '  category: conversion',
    '  tier: specialized',
    '  tags: []',
    '',
    'asset_origin: new',
    '',
    'properties: {}',
    '  # rated_power_kw:',
    '  #   value: 100',
    '  #   unit: kW',
    '  #   valid_range: {minimum: 0, maximum: null}',
    '',
    'interfaces: {}',
    '  # electricity_in:',
    '  #   type: in',
    '  #   carrier: electricity',
    '  #   unit: kW',
    '  #   valid_range: {minimum: 0, maximum: null}',
    '',
    'equations:',
    '  variables: {}',
    '  relations: []',
    '',
  ].join('\n')
}

// ---------------------------------------------------------------------------
// 草稿模型节(项目视图 draft.content.model; 1.9.0 自包含节点与名键连接)
// ---------------------------------------------------------------------------

/** 草稿自包含设备条目 → 前端 Device。 */
export function deviceFromDraft(d: DraftDeviceDto | DraftContentDeviceDto): Device {
  const origin: DeviceKind = d.asset_origin ?? d.kind ?? 'new'
  const properties =
    d.properties && typeof d.properties === 'object'
      ? (d.properties as Record<string, DevicePropertySpec>)
      : {}
  const interfaces =
    d.interfaces && typeof d.interfaces === 'object'
      ? (d.interfaces as Record<string, DeviceInterfaceSpec>)
      : {}
  const equations: DeviceEquationsSpec =
    d.equations && typeof d.equations === 'object'
      ? (d.equations as DeviceEquationsSpec)
      : { variables: {}, relations: [] }
  const predefined =
    d.predefined_interfaces && typeof d.predefined_interfaces === 'object'
      ? d.predefined_interfaces
      : {}
  return {
    name: d.name,
    ref: d.ref ?? d.name,
    display_name: d.display_name ?? d.name,
    ...(d.category !== undefined ? { category: d.category } : {}),
    asset_origin: origin,
    kind: origin,
    ...(d.names !== undefined ? { names: d.names } : {}),
    ...(d.source_prototype !== undefined ? { source_prototype: d.source_prototype } : {}),
    properties,
    interfaces,
    equations,
    predefined_interfaces: predefined,
    ...(d.economics !== undefined ? { economics: d.economics } : {}),
    ...(d.extensions !== undefined ? { extensions: d.extensions } : {}),
  }
}

/** 草稿内容连接条目 → 前端 Connection(2.0 名键端点)。 */
export function connFromDraft(c: DraftConnectionDto): Connection {
  return {
    name: c.name,
    from_device: c.from_device,
    from_port: c.from_port,
    to_device: c.to_device,
    to_port: c.to_port,
  }
}

/** 项目视图 draft.content.model → 前端 DraftModelSection(附带当前生效财务修订号)。 */
export function modelSectionFromView(view: ProjectViewResponseDto): {
  revision: number
  model: DraftModelSection
  effectiveFinanceRevision: number | null
} {
  return {
    revision: view.draft.revision,
    model: {
      devices: view.draft.content.model.devices.map(deviceFromDraft),
      connections: view.draft.content.model.connections.map(connFromDraft),
    },
    effectiveFinanceRevision: view.project.effective_finance_revision ?? null,
  }
}

/** 2.0 连接默认命名(与后端 upsert_connection 缺省名公式一致)。 */
export function connectionName(
  fromDevice: string,
  fromPort: string,
  toDevice: string,
  toPort: string,
): string {
  return `${fromDevice}.${fromPort}->${toDevice}.${toPort}`
}
