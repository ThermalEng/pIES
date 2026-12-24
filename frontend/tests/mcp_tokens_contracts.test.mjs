/**
 * 1.5.0-S1 专用 MCP 凭证前端契约、映射、客户端配置片段与双语 i18n 单测。
 *
 * 运行（Docker 内 frontend 目录）：
 *   node scripts/run-logic-tests.mjs mcp_tokens_contracts.test.mjs
 */

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { inflateRawSync } from 'node:zlib'
import {
  buildMcpClientConfigJson,
  createMcpToken,
  listMcpTokens,
  mapMcpTokenDtoToModel,
  revokeMcpToken,
} from '../src/features/auth/index.ts'
import { messagesZh } from '../src/i18n/messages_zh.ts'
import { messagesEn } from '../src/i18n/messages_en.ts'
import { PAGE_MESSAGES_ZH, PAGE_MESSAGES_EN } from '../src/i18n/pageMessages.ts'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

// 1. 纯映射与客户端配置片段
{
  const mapped = mapMcpTokenDtoToModel({
    id: 7,
    name: 'Cursor',
    token_prefix: 'pies_mcp_abc1234',
    allow_task_submission: true,
    status: 'active',
    created_at: '2026-12-03T12:00:00Z',
    expires_at: '2027-03-03T12:00:00Z',
    revoked_at: null,
  })
  check(
    'mapMcpTokenDtoToModel 保留字段与授权标识',
    mapped.id === 7 && mapped.allow_task_submission === true && mapped.status === 'active',
  )

  const snippet = buildMcpClientConfigJson('http://localhost:8080/', 'pies_mcp_secret_demo')
  const parsed = JSON.parse(snippet)
  check(
    'buildMcpClientConfigJson 生成规范 Streamable HTTP 配置',
    parsed.mcpServers?.pies?.type === 'http' &&
      parsed.mcpServers?.pies?.url === 'http://localhost:8080/api/mcp' &&
      parsed.mcpServers?.pies?.headers?.Authorization === 'Bearer pies_mcp_secret_demo',
  )
}

// 2. API 客户端请求路径与方法契约
{
  const origFetch = globalThis.fetch
  const calls = []
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method ?? 'GET', body: init.body })
    if (String(url).endsWith('/auth/mcp-tokens') && (init.method ?? 'GET') === 'GET') {
      return new Response(
        JSON.stringify({
          items: [
            {
              id: 1,
              name: 'Claude',
              token_prefix: 'pies_mcp_1111111',
              allow_task_submission: false,
              status: 'active',
              created_at: '2026-12-03T12:00:00Z',
              expires_at: null,
              revoked_at: null,
            },
          ],
          total: 1,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (String(url).endsWith('/auth/mcp-tokens') && init.method === 'POST') {
      return new Response(
        JSON.stringify({
          token: {
            id: 2,
            name: 'Cursor',
            token_prefix: 'pies_mcp_2222222',
            allow_task_submission: true,
            status: 'active',
            created_at: '2026-12-03T12:00:00Z',
            expires_at: '2027-01-02T12:00:00Z',
            revoked_at: null,
          },
          plaintext_token: 'pies_mcp_2222222_full_secret',
        }),
        { status: 201, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (String(url).endsWith('/auth/mcp-tokens/2/revoke') && init.method === 'POST') {
      return new Response(
        JSON.stringify({
          token: {
            id: 2,
            name: 'Cursor',
            token_prefix: 'pies_mcp_2222222',
            allow_task_submission: true,
            status: 'revoked',
            created_at: '2026-12-03T12:00:00Z',
            expires_at: '2027-01-02T12:00:00Z',
            revoked_at: '2026-12-03T12:05:00Z',
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    return new Response('{}', { status: 404 })
  }

  try {
    const listed = await listMcpTokens()
    check('listMcpTokens 映射列表', listed.length === 1 && listed[0].name === 'Claude')

    const created = await createMcpToken({
      name: 'Cursor',
      expires_in_days: 30,
      allow_task_submission: true,
    })
    check(
      'createMcpToken 返回 token 与一次性 plaintext_token',
      created.token.id === 2 && created.plaintext_token === 'pies_mcp_2222222_full_secret',
    )

    const revoked = await revokeMcpToken(2)
    check('revokeMcpToken 更新状态为 revoked', revoked.status === 'revoked')
    check('API 调用顺序与方法正确', calls.length === 3 && calls[2].method === 'POST')
  } finally {
    globalThis.fetch = origFetch
  }
}

// 3. 中英文 i18n 键完整同步
const requiredKeys = [
  'ies.diag.auth.mcp_token_invalid',
  'ies.diag.auth.mcp_scope_denied',
  'ies.diag.perm.mcp_task_submission_required',
  'ies.mcp.title',
  'ies.mcp.subtitle',
  'ies.mcp.name_label',
  'ies.mcp.name_placeholder',
  'ies.mcp.name_required',
  'ies.mcp.expiry_label',
  'ies.mcp.expiry_30d',
  'ies.mcp.expiry_90d',
  'ies.mcp.expiry_never',
  'ies.mcp.allow_submit_label',
  'ies.mcp.allow_submit_hint',
  'ies.mcp.create_submit',
  'ies.mcp.created_warning',
  'ies.mcp.plaintext_label',
  'ies.mcp.config_snippet_label',
  'ies.mcp.copy_token',
  'ies.mcp.copy_config',
  'ies.mcp.empty',
  'ies.mcp.scope_draft_only',
  'ies.mcp.scope_compute',
  'ies.mcp.status_active',
  'ies.mcp.status_expired',
  'ies.mcp.status_revoked',
  'ies.mcp.expires_at',
  'ies.mcp.expires_never_badge',
  'ies.mcp.created_at',
  'ies.mcp.revoke',
  'ies.mcp.revoked_notice',
  'ies.mcp.skill_title',
  'ies.mcp.skill_desc',
  'ies.mcp.skill_download',
]
for (const key of requiredKeys) {
  check(
    `i18n parity: ${key}`,
    typeof messagesZh[key] === 'string' &&
      messagesZh[key].length > 0 &&
      typeof messagesEn[key] === 'string' &&
      messagesEn[key].length > 0,
  )
}

for (const key of ['ies.help.skill_title', 'ies.help.skill_desc', 'ies.help.skill_download']) {
  check(
    `pageMessages parity: ${key}`,
    typeof PAGE_MESSAGES_ZH[key] === 'string' &&
      PAGE_MESSAGES_ZH[key].length > 0 &&
      typeof PAGE_MESSAGES_EN[key] === 'string' &&
      PAGE_MESSAGES_EN[key].length > 0,
  )
}

// 4. 1.5.0-S3 官方方法论 Skill 包静态分发与防漂移守卫（零复制 JSON Schema / 私有客户端 / 独立脚本）
function readZipEntries(buf) {
  const entries = new Map()
  let offset = 0
  while (offset + 30 <= buf.length && buf.readUInt32LE(offset) === 0x04034b50) {
    const method = buf.readUInt16LE(offset + 8)
    const compSize = buf.readUInt32LE(offset + 18)
    const nameLen = buf.readUInt16LE(offset + 26)
    const extraLen = buf.readUInt16LE(offset + 28)
    const nameStart = offset + 30
    const name = buf.subarray(nameStart, nameStart + nameLen).toString('utf8')
    const dataStart = nameStart + nameLen + extraLen
    const raw = buf.subarray(dataStart, dataStart + compSize)
    const data = method === 0 ? raw : method === 8 ? inflateRawSync(raw) : null
    if (data === null) throw new Error(`Unsupported ZIP method ${method} for ${name}`)
    entries.set(name, data.toString('utf8'))
    offset = dataStart + compSize
  }
  return entries
}

{
  const zipPath = resolve(process.cwd(), 'public/skills/pies-mcp-workflow.zip')
  const zipBuf = readFileSync(zipPath)
  check('官方 Skill ZIP 魔数合法 (PK\\x03\\x04)', zipBuf.length > 100 && zipBuf.readUInt32LE(0) === 0x04034b50)

  const entries = readZipEntries(zipBuf)
  const names = [...entries.keys()]
  check(
    '官方 Skill 包含 SKILL.md 与两个方法论参考文档',
    entries.has('pies-mcp-workflow/SKILL.md') &&
      entries.has('pies-mcp-workflow/references/excel-cleaning-checklist.md') &&
      entries.has('pies-mcp-workflow/references/artifact-authoring-examples.md'),
    JSON.stringify(names),
  )

  const forbiddenExts = ['.py', '.js', '.mjs', '.cjs', '.ts', '.sh', '.json']
  check(
    '官方 Skill 不包含独立校验脚本或复制的 JSON Schema 文件',
    names.every((n) => !forbiddenExts.some((ext) => n.toLowerCase().endsWith(ext))),
    JSON.stringify(names),
  )

  const forbiddenSnippets = [
    '"$schema"',
    'json-schema.org',
    'pies_sdk',
    'requests.post',
    'httpx.Client',
    "fetch('/api/",
    'fetch("/api/',
  ]
  for (const [entryName, text] of entries.entries()) {
    for (const bad of forbiddenSnippets) {
      check(
        `官方 Skill 反漂移守卫 (${entryName} 不含 ${bad})`,
        !text.includes(bad),
      )
    }
  }
  const skillMd = entries.get('pies-mcp-workflow/SKILL.md') ?? ''
  check(
    'SKILL.md 引导实时调用 MCP 发现工具',
    skillMd.includes('get_public_contract') &&
      skillMd.includes('get_platform_semantics') &&
      skillMd.includes('list_enabled_devices') &&
      skillMd.includes('list_available_plugins'),
  )
  const excelMd = entries.get('pies-mcp-workflow/references/excel-cleaning-checklist.md') ?? ''
  const authorMd = entries.get('pies-mcp-workflow/references/artifact-authoring-examples.md') ?? ''
  check(
    'Skill 包覆盖五份导航、双语手册模板与按需展开',
    ['start', 'concepts', 'modeling', 'results', 'extensions'].every(
      name => skillMd.includes(`pies://guide/${name}`) ||
        skillMd.includes('pies://guide/{start,concepts,modeling,results,extensions}'),
    ) && ['pies://manual/{locale}/{doc_id}', 'get_draft_command_schema', 'device_name',
      'plugin_ref', 'financial_sections', 'outputSchema'].every(key => skillMd.includes(key)),
  )
  check(
    'Skill 和引用文档使用当前八个 Prompt，移除旧的合并入口',
    ['inspect_project', 'model_energy_project', 'clean_excel_to_dataset', 'configure_planning',
      'review_before_submission', 'analyze_task_results', 'author_device_model', 'author_algorithm_plugin']
      .every(name => skillMd.includes(name)) &&
      excelMd.includes('clean_excel_to_dataset') &&
      ['author_device_model', 'author_algorithm_plugin'].every(name => authorMd.includes(name)) &&
      ![skillMd, excelMd, authorMd].some(doc => doc.includes('author_device_or_plugin')),
  )
  check(
    'Skill 区分协议、工具和校验报告的纠错位置',
    ['-32602', 'error.data.errors[].path', 'error.location.field', 'error.fix_hint',
      'report.diagnostics[]', 'report.blocks_submit'].every(key => skillMd.includes(key)),
  )
  check(
    'Skill 建项目时使用 create_project 的 baseline_scenario_mode 入参',
    skillMd.includes('`baseline_scenario_mode`') && !/`create_project`[^\n]*`scenario_mode`/.test(skillMd),
  )
  check(
    'Skill 不将 construction_payments 对象数组误写为 JSON 数值',
    skillMd.includes('`construction_payments`') && /\{\s*t,\s*ratio\s*\}/.test(skillMd) &&
      !/JSON[- ]number\s+`construction_payments`/i.test(skillMd),
  )
  check(
    'excel-cleaning-checklist.md 统一使用 ies.device-data 且涵盖 ies.data_generator.monthly_tou',
    excelMd.includes('ies.data_generator.monthly_tou') &&
      !excelMd.includes('monthly_daily') &&
      !excelMd.includes('price-series-csv') &&
      excelMd.includes('device-data-csv') &&
      excelMd.includes('# dataset_id'),
  )
  check(
    '官方 Skill 不引用不存在的 get_dataset_window 工具',
    !skillMd.includes('get_dataset_window') && !excelMd.includes('get_dataset_window'),
  )
}

console.log()
if (failures > 0) {
  console.log(`共 ${failures} 项失败`)
  process.exit(1)
}
console.log('MCP 凭证前端契约测试全部通过')
