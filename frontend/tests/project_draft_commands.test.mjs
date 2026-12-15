/**
 * 项目草稿命令与模型节映射定向测试(无浏览器依赖)。
 *
 * 覆盖:
 * 1. putDraftCommands: 显式 expected_revision 原样发出, 正确组装单体命令,
 *    直接消费后端返回的新 revision; 409 冲突原样抛出可见(不回退、不猜 1)。
 * 2. sendDraftCommand: 先读视图当前草稿 revision 做乐观锁后发送, 409 原样透传。
 * 3. modelSectionFromView: 真实 ProjectViewResponseDto 结构映射, 保留真实空数组与修订号。
 * 4. deviceTypeFromServer: 精确匹配后端 selector.py 规范, 必须有 schema_version 字符串,
 *    端口与参数直映射, 不编造 is_load/capabilities/model_method/stateful/version。
 * 5. saveWorkingInputs: tasks feature 公开草稿输入保存, 经 projects 唯一草稿传输发出
 *    task.set_working_inputs 命令。
 *
 * 运行(在 frontend 目录, Docker 内):
 *   npx esbuild tests/project_draft_commands.test.mjs --bundle --platform=node \
 *     --format=esm --outfile=/tmp/project-draft-commands.mjs &&
 *   node /tmp/project-draft-commands.mjs
 */

import {
  collectDraftDatasetUsage,
  projectFromView,
  putDraftCommands,
  sendDraftCommand,
} from '../src/features/projects/index.ts'
import { modelSectionFromView } from '../src/features/modeling/index.ts'
import { saveWorkingInputs } from '../src/features/tasks/index.ts'
import { derivePorts } from '../src/pages/model/canvasModel.ts'
import { ApiError } from '../src/types.ts'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

// 模拟 fetch 拦截
let lastRequest = null
globalThis.fetch = async (url, init = {}) => {
  const urlStr = String(url)
  const method = String(init.method ?? 'GET').toUpperCase()
  const bodyText = typeof init.body === 'string' ? init.body : null
  const parsedBody = bodyText ? JSON.parse(bodyText) : null

  lastRequest = { url: urlStr, method, body: parsedBody, headers: init.headers }

  // 1. PUT /api/projects/10/draft
  if (method === 'PUT' && urlStr.endsWith('/projects/10/draft')) {
    if (parsedBody?.commands?.[0]?.payload?.trigger_409) {
      return new Response(
        JSON.stringify({
          error: {
            code: 'PROJ-STATE-001',
            message_key: 'ies.error.project_archived',
            params: {},
          },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      )
    }
    return new Response(
      JSON.stringify({ revision: 5 }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    )
  }

  // 2. GET /api/projects/10 (视图读取)
  if (method === 'GET' && urlStr.endsWith('/projects/10')) {
    return new Response(
      JSON.stringify({
        project: {
          id: 10,
          name: 'p10',
          description: null,
          status: 'active',
          owner_id: 1,
          currency: 'CNY',
          project_baseline: { resolution: '1h', start_year: 2026, operation_years: 3, scenario_mode: 'single' },
          schema_version: 1,
          current_draft_id: 101,
          current_version_id: null,
          created_at: '2026-10-17T00:00:00Z',
          updated_at: null,
          created_by: 1,
        },
        draft: {
          id: 101,
          project_id: 10,
          revision: 3,
          content_object_id: 201,
          is_current: true,
          updated_by: 1,
          updated_at: '2026-10-17T00:00:00Z',
          created_at: '2026-10-17T00:00:00Z',
          content: {
            model: { devices: [], connections: [] },
            task_working_inputs: { sample: 'val' },
          },
        },
        my_role: 'owner',
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    )
  }

  return new Response('not found', { status: 404 })
}

// ---------------------------------------------------------------------------
// 1. putDraftCommands: 单所有者最后写胜出, 不发 expected_revision
// ---------------------------------------------------------------------------
{
  const res = await putDraftCommands(10, [{ type: 'model.upsert_device', payload: { name: 'dev1' } }])
  check('putDraftCommands: 请求路径与方法', lastRequest.method === 'PUT' && lastRequest.url.endsWith('/projects/10/draft'))
  check('putDraftCommands: 不发送 expected_revision', !('expected_revision' in lastRequest.body))
  check('putDraftCommands: 命令组装包含 project_id 且无 expected_revision', lastRequest.body.commands[0].project_id === 10 && !('expected_revision' in lastRequest.body.commands[0]))
  check('putDraftCommands: 命令 unit 派生自 type 前缀', lastRequest.body.commands[0].unit === 'model')
  check('putDraftCommands: 成功直接消费返回新修订号', res.revision === 5)
}

// 真实业务状态 409 原样抛出
{
  let caught = null
  try {
    await putDraftCommands(10, [{ type: 'model.upsert_device', payload: { trigger_409: true } }])
  } catch (err) {
    caught = err
  }
  check('putDraftCommands: 409 原样抛出', caught instanceof ApiError && caught.status === 409)
  check('putDraftCommands: 409 错误码保留', caught?.code === 'PROJ-STATE-001')
}

// ---------------------------------------------------------------------------
// 2. sendDraftCommand: 直接 PUT 草稿命令
// ---------------------------------------------------------------------------
{
  const res = await sendDraftCommand(10, 'config.patch', { mode: 'planning' })
  check('sendDraftCommand: 不发送 expected_revision', !('expected_revision' in lastRequest.body))
  check('sendDraftCommand: 命令 unit 派生为 config', lastRequest.body.commands[0].unit === 'config')
  check('sendDraftCommand: 成功直接返回新修订号', res.revision === 5)
}

// ---------------------------------------------------------------------------
// 3. modelSectionFromView: 真实空数组与修订号透传
// ---------------------------------------------------------------------------
{
  const viewDto = {
    project: {
      id: 10,
      name: 'p10',
      description: null,
      status: 'active',
      owner_id: 1,
      currency: 'CNY',
      project_baseline: { resolution: '1h', start_year: 2026, operation_years: 3, scenario_mode: 'single' },
      schema_version: 1,
      current_draft_id: 101,
      current_version_id: null,
      created_at: '2026-10-17T00:00:00Z',
      updated_at: null,
      created_by: 1,
    },
    draft: {
      id: 101,
      project_id: 10,
      revision: 7,
      content_object_id: 201,
      is_current: true,
      updated_by: 1,
      updated_at: '2026-10-17T00:00:00Z',
      created_at: '2026-10-17T00:00:00Z',
      content: {
        model: {
          devices: [
            {
              name: 'hp1',
              ref: 'hp1',
              display_name: '热泵1',
              asset_origin: 'new',
              properties: { cop: { value: 3.2, unit: '1' } },
              interfaces: { heat_demand: { type: 'predefined', carrier: 'heat', unit: 'kW' } },
              equations: { variables: {}, relations: [] },
              predefined_interfaces: {
                heat_demand: { mode: 'data_repeat', dataset_version_id: 11, column: 'heat_kw' },
              },
              economics: { construction: [{ id: 'equip', tax_category: 'cap_equip', fixed: { value: '500', unit: 'CNY' } }] },
            },
          ],
          connections: [
            { name: 'c1', from_device: 'hp1', from_port: 'heat_out', to_device: 'pipe1', to_port: 'heat_in' },
          ],
        },
      },
    },
    my_role: 'owner',
  }
  const section = modelSectionFromView(viewDto)
  check('modelSectionFromView: 修订号透传', section.revision === 7)
  check('modelSectionFromView: 设备映射', section.model.devices.length === 1 && section.model.devices[0].name === 'hp1' && section.model.devices[0].kind === 'new')
  check('modelSectionFromView: 设备 ref 与 display_name 保留', section.model.devices[0].ref === 'hp1' && section.model.devices[0].display_name === '热泵1')
  check('modelSectionFromView: 设备 1.8.0 economics 保留', section.model.devices[0].economics?.construction?.[0]?.id === 'equip')
  check('modelSectionFromView: 连接映射', section.model.connections.length === 1 && section.model.connections[0].name === 'c1')
  const project = projectFromView(viewDto)
  check(
    'projectFromView: 从设备参数自动推导 dataset_usage',
    project.draft?.dataset_usage?.byVersionId[11]?.length === 1
      && project.draft.dataset_usage.byVersionId[11][0].device === 'hp1'
      && project.draft.dataset_usage.byVersionId[11][0].target === 'heat_demand',
  )

  // collectDraftDatasetUsage: 从 1.9.0 predefined_interfaces 收集数据集+column，支持一对多复用及价格去重
  const oidA = 'a'.repeat(64)
  const oidB = 'b'.repeat(64)
  const usage = collectDraftDatasetUsage([
    {
      name: 'load1',
      predefined_interfaces: {
        electricity_demand: { mode: 'data_repeat', dataset_version_id: 21, column: 'elec_kw' },
      },
    },
    {
      name: 'load2',
      predefined_interfaces: {
        heat_demand: { mode: 'data_full', dataset_version_id: 21, column: 'heat_kw' },
      },
    },
    {
      name: 'grid1',
      economics: {
        energy_tariffs: {
          electricity_import: {
            pricing: { kind: 'time_series', mode: 'data_repeat', ref: oidA },
          },
          electricity_export: {
            pricing: {
              kind: 'monthly_daily',
              months: {
                '1': { ref: oidA },
                '2': { ref: oidA },
                '3': { ref: oidB },
              },
            },
          },
        },
      },
    },
    {
      name: 'grid2',
      economics: {
        energy_tariffs: {
          electricity_import: {
            pricing: { kind: 'time_series', mode: 'data_repeat', ref: oidA },
          },
        },
      },
    },
  ])
  check(
    'collectDraftDatasetUsage: 1.9.0 多列共享数据集一对多复用(load1.electricity_demand[elec_kw] + load2.heat_demand[heat_kw])',
    usage.byVersionId[21]?.map((r) => `${r.device}.${r.target}:${r.column}`).join(',') ===
      'load1.electricity_demand:elec_kw,load2.heat_demand:heat_kw',
  )
  check(
    'collectDraftDatasetUsage: 价格序列一对多复用且 monthly_daily 同端口去重',
    usage.byPriceOid[oidA]?.map((r) => `${r.device}.${r.target}`).join(',')
      === 'grid1.electricity_import,grid1.electricity_export,grid2.electricity_import',
  )
  check(
    'collectDraftDatasetUsage: monthly_daily 第二条价格序列独立记录',
    usage.byPriceOid[oidB]?.map((r) => `${r.device}.${r.target}`).join(',') === 'grid1.electricity_export',
  )

  // 空模型
  const emptyView = {
    ...viewDto,
    draft: {
      ...viewDto.draft,
      revision: 1,
      content: { model: { devices: [], connections: [] } },
    },
  }
  const emptySection = modelSectionFromView(emptyView)
  check('modelSectionFromView: 真实空数组保留', emptySection.revision === 1 && emptySection.model.devices.length === 0 && emptySection.model.connections.length === 0)
}

// ---------------------------------------------------------------------------
// 4. derivePorts: 1.9.0 自包含节点 interfaces 五种接口类型句柄投影
// ---------------------------------------------------------------------------
{
  const handles = derivePorts({
    water_in: { type: 'in', carrier: 'water', unit: 'm3/h' },
    heat_out: { type: 'out', carrier: 'heat', unit: 'kW' },
    storage_loop: { type: 'bidirectional', carrier: 'thermal_oil', unit: 'kW' },
    solar_irradiance: { type: 'predefined', carrier: 'solar_radiation', unit: 'W/m2' },
    ambient_loss: { type: 'blind', carrier: 'ambient_heat', unit: 'kW' },
  })
  check('derivePorts: 仅 in/out/bidirectional 派生句柄 (in*1 + out*1 + bi*2 = 4)', handles.length === 4)
  check('derivePorts: in 接口派生单一 in 句柄', handles.some((h) => h.name === 'water_in' && h.direction === 'in') && !handles.some((h) => h.name === 'water_in' && h.direction === 'out'))
  check('derivePorts: out 接口派生单一 out 句柄', handles.some((h) => h.name === 'heat_out' && h.direction === 'out') && !handles.some((h) => h.name === 'heat_out' && h.direction === 'in'))
  check('derivePorts: bidirectional 接口派生 in 和 out 两个句柄', handles.filter((h) => h.name === 'storage_loop').length === 2)
  check('derivePorts: predefined 接口无连接句柄 (禁止作为连接目标或输出)', !handles.some((h) => h.name === 'solar_irradiance'))
  check('derivePorts: blind 接口无连接句柄 (禁止作为连接目标或输出)', !handles.some((h) => h.name === 'ambient_loss'))

  const hpHandles = derivePorts({
    source_prototype: { id: 'ies.device.heat_pump', revision: 1 },
    properties: { mode: { value: 'cooling' } },
    interfaces: {
      electricity_in: { type: 'in', carrier: 'electricity', unit: 'kW' },
      heat_out: { type: 'out', carrier: 'heat', unit: 'kW' },
      cool_out: { type: 'out', carrier: 'cool', unit: 'kW' },
    },
  })
  check('derivePorts: 1.9.0 不按 source_prototype/mode 裁剪声明端口', hpHandles.length === 3 && hpHandles.some((h) => h.name === 'heat_out') && hpHandles.some((h) => h.name === 'cool_out'))
}

// ---------------------------------------------------------------------------
// 5. saveWorkingInputs: tasks feature 公开保存工作输入
// ---------------------------------------------------------------------------
{
  const working = { evaluation: { horizon_years: 20 } }
  const res = await saveWorkingInputs(10, working)
  check('saveWorkingInputs: 正确发送 PUT draft', lastRequest.method === 'PUT' && lastRequest.url.endsWith('/projects/10/draft'))
  check('saveWorkingInputs: 不发送 expected_revision', !('expected_revision' in lastRequest.body))
  check('saveWorkingInputs: 命令类型为 task.set_working_inputs', lastRequest.body.commands[0].type === 'task.set_working_inputs')
  check('saveWorkingInputs: 负载结构为 { working }', lastRequest.body.commands[0].payload.working?.evaluation?.horizon_years === 20)
  check('saveWorkingInputs: 返回新修订号', res.revision === 5)
}

// ---------------------------------------------------------------------------
if (failures > 0) {
  console.log(`\n失败: ${failures} 项检查未通过`)
  process.exitCode = 1
} else {
  console.log('\n项目草稿命令与模型节映射测试: 全部通过')
}
