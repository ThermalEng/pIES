/**
 * 1.5.0-S1 专用 MCP 凭证前端契约、映射、客户端配置片段与双语 i18n 单测。
 *
 * 运行（Docker 内 frontend 目录）：
 *   node scripts/run-logic-tests.mjs mcp_tokens_contracts.test.mjs
 */

import {
  buildMcpClientConfigJson,
  createMcpToken,
  listMcpTokens,
  mapMcpTokenDtoToModel,
  revokeMcpToken,
} from '../src/features/auth/index.ts'
import { messagesZh } from '../src/i18n/messages_zh.ts'
import { messagesEn } from '../src/i18n/messages_en.ts'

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

console.log()
if (failures > 0) {
  console.log(`共 ${failures} 项失败`)
  process.exit(1)
}
console.log('MCP 凭证前端契约测试全部通过')
