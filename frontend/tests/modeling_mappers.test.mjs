/**
 * 建模 feature mapper 纯函数单元测试（1.9.0 自包含设备原型与草稿映射）。
 */

import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

let failures = 0
function check(name, cond, detail = '') {
  const ok = cond ? 'PASS' : 'FAIL'
  if (!cond) failures++
  console.log(`[${ok}] ${name}${detail ? ` — ${detail}` : ''}`)
}

const md = require('/tmp/modeling-mappers.cjs')

check('数字: 普通小数', md.parseFiniteNumber('3.2') === 3.2)
check('数字: 整数', md.parseFiniteNumber('42') === 42)
check('数字: 科学计数', md.parseFiniteNumber('1e3') === 1000)
check('数字: 空串拒绝', md.parseFiniteNumber('') === null)
check('数字: NaN 拒绝', md.parseFiniteNumber('NaN') === null)
check('数字: 十六进制拒绝', md.parseFiniteNumber('0x10') === null)

const vr = md.validRangeFromServer({ minimum: 0, maximum: 1000000 })
check('范围: 解析双边界', vr && vr.minimum === 0 && vr.maximum === 1000000)
check('范围: 值在区间内', md.numberInRange(5, { minimum: 0, maximum: 10 }) === true)
check('范围: 超界拒绝', md.numberInRange(-1, { minimum: 0, maximum: 10 }) === false)

check('ID: 合法三段命名空间 ID', md.isValidDeviceId('acme.device.heat_pump') === true)
check('ID: 合法四段个人原型 ID', md.isValidDeviceId('user.0123456789ab.device.custom_hp') === true)
check('ID: 非 device 段拒绝', md.isValidDeviceId('acme.solver.highs') === false)
check('ID: 大写拒绝', md.isValidDeviceId('Acme.device.Heat') === false)
check('ID: 空串拒绝', md.isValidDeviceId('') === false)

const skeleton = md.buildYamlSkeleton()
check('骨架: 顶层 schema', skeleton.includes('schema: ies.device-model'))
check('骨架: 1.9.0 强制分类 category & tier', skeleton.includes('category: conversion') && skeleton.includes('tier: specialized'))
check('骨架: asset_origin: new', skeleton.includes('asset_origin: new'))
check('骨架: 五核心节齐全', ['device:', 'properties: {}', 'interfaces: {}', 'equations:'].every((k) => skeleton.includes(k)))

const dev = md.deviceFromDraft({
  name: 'hp1',
  asset_origin: 'new',
  names: { 'zh-CN': '热泵', 'en-US': 'HP' },
  source_prototype: { id: 'ies.device.heat_pump', revision: 3 },
  properties: { cop: { value: 3.5, unit: '1' } },
  interfaces: { heat_out: { type: 'out', carrier: 'heat', unit: 'kW' } },
  equations: { variables: {}, relations: [] },
  predefined_interfaces: {},
})
check('deviceFromDraft: 保留 1.9.0 字段', dev.asset_origin === 'new' && dev.source_prototype?.id === 'ies.device.heat_pump' && dev.properties.cop.value === 3.5)
check('connectionName: 标准端点命名', md.connectionName('hp1', 'heat_out', 'load1', 'heat_in') === 'hp1.heat_out->load1.heat_in')

console.log(`\nmodeling mapper 测试: ${failures === 0 ? '全部通过' : `${failures} 个失败`}`)
process.exit(failures === 0 ? 0 : 1)
