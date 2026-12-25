/**
 * 建模画布 1.9.0 自包含节点草稿映射单元测试。
 */

import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

let failures = 0
function check(name, cond, detail = '') {
  const ok = cond ? 'PASS' : 'FAIL'
  if (!cond) failures++
  console.log(`[${ok}] ${name}${detail ? ` — ${detail}` : ''}`)
}

const cm = require('/tmp/modeling-draft-mapper.cjs')

const hp = cm.deviceFromDraft(
  {
    name: 'hp1',
    asset_origin: 'new',
    names: { 'zh-CN': '热泵', 'en-US': 'Heat Pump' },
    source_prototype: { id: 'ies.device.heat_pump', revision: 3 },
    properties: {
      cop: { value: 3.5, unit: '1' },
      rated_heat_kw: { value: 100, unit: 'kW' },
    },
    interfaces: {
      electricity_in: { type: 'in', carrier: 'electricity', unit: 'kW' },
      heat_out: { type: 'out', carrier: 'heat', unit: 'kW' },
    },
    equations: { variables: {}, relations: [] },
    predefined_interfaces: {},
    economics: {
      construction: [{ id: 'equip', tax_category: 'cap_equip', fixed: { value: '1000', unit: 'CNY' } }],
    },
  },
  { x: 80, y: 80 },
)
check('设备 id 即设备名(名键)', hp.id === 'hp1')
check('1.9.0 自包含属性/端口/来源原样透传', hp.kind === 'new' && hp.properties.cop.value === 3.5 && hp.sourcePrototype?.id === 'ies.device.heat_pump')
check('设备 economics 原样透传', hp.economics?.construction?.[0]?.id === 'equip')

const byName = new Map([
  ['hp1', hp],
  [
    'pipe1',
    cm.deviceFromDraft(
      {
        name: 'pipe1',
        asset_origin: 'new',
        properties: {},
        interfaces: {
          heat_in: { type: 'in', carrier: 'heat', unit: 'kW' },
          heat_out: { type: 'out', carrier: 'heat', unit: 'kW' },
        },
        equations: { variables: {}, relations: [] },
        predefined_interfaces: {},
      },
      { x: 340, y: 80 },
    ),
  ],
])
const conn = cm.connectionFromDraft(
  { name: 'c2', from_device: 'hp1', from_port: 'heat_out', to_device: 'pipe1', to_port: 'heat_in' },
  byName,
)
check('合法端点连接解析成功(无需外置 specOf)', conn !== null)
check('连接 id 即服务端连接名', conn && conn.id === 'c2')
check('句柄为载能:方向:端口名', conn && conn.fromHandle === 'heat:out:heat_out' && conn.toHandle === 'heat:in:heat_in')
check('边载能为 heat', conn && conn.carrier === 'heat')

check(
  '未知端口名返回 null',
  cm.connectionFromDraft(
    { name: 'cb', from_device: 'hp1', from_port: 'heat_nope', to_device: 'pipe1', to_port: 'heat_in' },
    byName,
  ) === null,
)
check(
  '未知设备返回 null',
  cm.connectionFromDraft(
    { name: 'cb', from_device: 'hp1', from_port: 'heat_out', to_device: 'ghost', to_port: 'heat_in' },
    byName,
  ) === null,
)
check(
  '源端方向不匹配返回 null',
  cm.connectionFromDraft(
    { name: 'cb', from_device: 'hp1', from_port: 'electricity_in', to_device: 'pipe1', to_port: 'heat_in' },
    byName,
  ) === null,
)

const nullCapHp = cm.deviceFromDraft(
  {
    name: 'hp_null',
    asset_origin: 'new',
    properties: {
      cop: { value: 3.2, unit: '1' },
      rated_heat_kw: { value: null, unit: 'kW', valid_range: { minimum: 0, maximum: null } },
    },
    interfaces: {},
    equations: { variables: {}, relations: [] },
    predefined_interfaces: {},
  },
  { x: 0, y: 0 },
)
const nullCapKey = cm.capacityPropertyKey(nullCapHp.properties)
check('capacityPropertyKey 识别 value=null 的额定容量属性', nullCapKey === 'rated_heat_kw')
check('propertyNumber 对 value=null 返回 null', cm.propertyNumber(nullCapHp.properties, nullCapKey) === null)
check('deviceFromDraft 保留属性 value: null', nullCapHp.properties.rated_heat_kw.value === null)

console.log(failures === 0 ? '\n草稿映射测试: 全部通过' : `\n共 ${failures} 项失败`)
process.exit(failures === 0 ? 0 : 1)
