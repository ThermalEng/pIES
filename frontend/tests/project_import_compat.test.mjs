/**
 * 项目包导入插件兼容性映射、项目兼容检查 API 与双语 i18n 定向测试（无浏览器依赖）。
 *
 * 运行（Docker 内 frontend 目录）：
 *   node scripts/run-logic-tests.mjs project_import_compat.test.mjs
 */

import { confirmFromServer } from '../src/features/project-import/mappers.ts'
import {
  consumeImportCompatHandled,
  getProjectPluginCompatibility,
  markImportCompatHandled,
  upgradeProjectPluginInstances,
} from '../src/features/projects/index.ts'
import { messagesEn } from '../src/i18n/messages_en.ts'
import { messagesZh } from '../src/i18n/messages_zh.ts'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

const sampleProjectDto = {
  id: 108,
  name: '导入示范园区',
  description: null,
  status: 'active',
  owner_id: 3,
  currency: 'CNY',
  project_baseline: {
    resolution: '1h',
    start_year: 2026,
    operation_years: 2,
    scenario_mode: 'single',
  },
  schema_version: 1,
  current_draft_id: 12,
  current_version_id: null,
  created_at: '2026-12-24T00:00:00Z',
  updated_at: '2026-12-24T00:00:00Z',
  created_by: 3,
}

// 1. confirmFromServer 映射 plugin_compatibility（完整与缺省两种形态）
{
  const compatPayload = {
    auto_upgraded: [
      {
        instance_key: 'calc_config:generator',
        scope: 'calc_config',
        slot: 'generator',
        dataset_id: null,
        dataset_name: null,
        kind: 'generator',
        stable_id: 'ies.generator.highs_milp',
        is_official: true,
        from_version: '1.3.1',
        to_version: '1.4.0',
        upgrade_mode: 'auto_compatible',
      },
    ],
    failed_official: [],
    pending_items: [
      {
        instance_key: 'calc_config:evaluator:acme.evaluator.carbon',
        scope: 'calc_config',
        slot: 'evaluator',
        dataset_id: null,
        dataset_name: null,
        kind: 'evaluator',
        stable_id: 'acme.evaluator.carbon',
        is_official: false,
        instance_version: '1.0.0',
        installed_version: '2.0.0',
        status: 'upgradeable',
        upgrade_mode: 'plugin_script',
        reason_code: 'version_mismatch_script_upgradeable',
        message: '插件提供升级脚本可执行迁移',
        via_deprecated_wrapper: false,
      },
    ],
    report: {
      project_id: 108,
      compatible: false,
      upgradeable_count: 1,
      incompatible_count: 0,
      items: [],
    },
  }

  const mapped = confirmFromServer({
    project: sampleProjectDto,
    my_role: 'owner',
    plugin_compatibility: compatPayload,
  })
  check(
    'confirmFromServer: 透传 project / myRole / pluginCompatibility',
    mapped.project.id === 108
      && mapped.myRole === 'owner'
      && mapped.pluginCompatibility !== null
      && mapped.pluginCompatibility.auto_upgraded.length === 1
      && mapped.pluginCompatibility.auto_upgraded[0].stable_id === 'ies.generator.highs_milp'
      && mapped.pluginCompatibility.pending_items.length === 1
      && mapped.pluginCompatibility.pending_items[0].stable_id === 'acme.evaluator.carbon',
  )

  const mappedMissing = confirmFromServer({
    project: sampleProjectDto,
    my_role: 'owner',
  })
  check(
    'confirmFromServer: 缺省 plugin_compatibility 时归一化为 null',
    mappedMissing.pluginCompatibility === null && mappedMissing.project.id === 108,
  )
}

// 2. getProjectPluginCompatibility & upgradeProjectPluginInstances HTTP 传输
{
  const requests = []
  globalThis.fetch = async (url, init = {}) => {
    const urlStr = String(url)
    const method = String(init.method ?? 'GET').toUpperCase()
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : null
    requests.push({ url: urlStr, method, body })

    if (method === 'GET' && urlStr.endsWith('/projects/108/plugin-compatibility')) {
      return new Response(
        JSON.stringify({
          project_id: 108,
          compatible: false,
          upgradeable_count: 1,
          incompatible_count: 0,
          items: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (method === 'POST' && urlStr.endsWith('/projects/108/plugin-compatibility/upgrade')) {
      return new Response(
        JSON.stringify({
          project_id: 108,
          upgraded: [],
          failed: [],
          calculation_config_revision: 2,
          report: {
            project_id: 108,
            compatible: true,
            upgradeable_count: 0,
            incompatible_count: 0,
            items: [],
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    return new Response('not found', { status: 404 })
  }

  const report = await getProjectPluginCompatibility(108)
  check(
    'getProjectPluginCompatibility: GET /projects/108/plugin-compatibility',
    requests[0].method === 'GET'
      && requests[0].url.endsWith('/projects/108/plugin-compatibility')
      && report.compatible === false
      && report.upgradeable_count === 1,
  )

  const resTargeted = await upgradeProjectPluginInstances(108, ['calc_config:generator'])
  check(
    'upgradeProjectPluginInstances: 传递 target_keys',
    requests[1].method === 'POST'
      && requests[1].url.endsWith('/projects/108/plugin-compatibility/upgrade')
      && Array.isArray(requests[1].body?.target_keys)
      && requests[1].body.target_keys[0] === 'calc_config:generator'
      && resTargeted.report.compatible === true,
  )

  await upgradeProjectPluginInstances(108)
  check(
    'upgradeProjectPluginInstances: 省略 targetKeys 时发送空对象',
    requests[2].method === 'POST'
      && Object.keys(requests[2].body ?? {}).length === 0,
  )
}

// 3. markImportCompatHandled / consumeImportCompatHandled 一次性标记
{
  const store = new Map()
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)) },
    removeItem: (k) => { store.delete(k) },
  }
  check('consumeImportCompatHandled: 未标记时返回 false', consumeImportCompatHandled(108) === false)
  markImportCompatHandled(108)
  check('consumeImportCompatHandled: 首次消费返回 true', consumeImportCompatHandled(108) === true)
  check('consumeImportCompatHandled: 二次消费已清除返回 false', consumeImportCompatHandled(108) === false)
}

// 4. 中英文 ies.plugin_compat.* i18n 键完整同步
const requiredKeys = [
  'ies.plugin_compat.title_upgrade_prompt',
  'ies.plugin_compat.title_incompatible',
  'ies.plugin_compat.upgradeable_hint',
  'ies.plugin_compat.incompatible_hint',
  'ies.plugin_compat.action_upgrade',
  'ies.plugin_compat.action_later',
  'ies.plugin_compat.action_skip',
  'ies.plugin_compat.action_next',
  'ies.plugin_compat.upgrading',
  'ies.plugin_compat.upgrade_failed',
  'ies.plugin_compat.upgrade_partial_failed',
  'ies.plugin_compat.mode_auto',
  'ies.plugin_compat.mode_script',
  'ies.plugin_compat.scope_calc_config',
  'ies.plugin_compat.scope_data_generator',
  'ies.plugin_compat.import_auto_upgraded',
]
for (const key of requiredKeys) {
  const zhVal = messagesZh[key]
  const enVal = messagesEn[key]
  check(
    `i18n 键存在且非空: ${key}`,
    typeof zhVal === 'string' && zhVal.trim().length > 0
      && typeof enVal === 'string' && enVal.trim().length > 0,
  )
}

if (failures > 0) {
  console.error(`\nFAILED: ${failures} checks`)
  process.exit(1)
}
console.log('\nALL CHECKS PASSED')
