/**
 * 轻量项目克隆前端契约、请求映射与双语 i18n 定向测试（无浏览器依赖）。
 *
 * 运行（Docker 内 frontend 目录）：
 *   node scripts/run-logic-tests.mjs project_clone.test.mjs
 */

import {
  cloneProject,
  cloneRequestFromInput,
} from '../src/features/projects/index.ts'
import { messagesZh } from '../src/i18n/messages_zh.ts'
import { messagesEn } from '../src/i18n/messages_en.ts'
import { ApiError } from '../src/types.ts'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

// 1. cloneRequestFromInput 纯映射
{
  const empty = cloneRequestFromInput()
  check('cloneRequestFromInput: 无参返回空对象', Object.keys(empty).length === 0)

  const named = cloneRequestFromInput({ name: '方案 B' })
  check(
    'cloneRequestFromInput: 仅透传显式提供的 name',
    named.name === '方案 B' && !('description' in named),
  )

  const both = cloneRequestFromInput({ name: '方案 C', description: '说明' })
  check(
    'cloneRequestFromInput: 同时透传 name 与 description',
    both.name === '方案 C' && both.description === '说明',
  )
}

// 2. cloneProject HTTP 传输与错误透传
let lastRequest = null
globalThis.fetch = async (url, init = {}) => {
  const urlStr = String(url)
  const method = String(init.method ?? 'GET').toUpperCase()
  const body = typeof init.body === 'string' ? JSON.parse(init.body) : null
  lastRequest = { url: urlStr, method, body }

  if (method === 'POST' && urlStr.endsWith('/projects/42/clone')) {
    if (body?.name === '已存在项目') {
      return new Response(
        JSON.stringify({
          error: {
            code: 'CONFLICT',
            message_key: 'ies.error.conflict',
            params: { name: '已存在项目' },
          },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      )
    }
    return new Response(
      JSON.stringify({
        project: {
          id: 99,
          name: body?.name ?? '原项目 (副本)',
          description: body?.description ?? '源描述',
          status: 'active',
          owner_id: 7,
          currency: 'CNY',
          project_baseline: { resolution: '1h', start_year: 2026, scenario_mode: 'single' },
          schema_version: 1,
          current_draft_id: 501,
          current_version_id: null,
          created_at: '2026-11-30T00:00:00Z',
          updated_at: '2026-11-30T00:00:00Z',
          created_by: 7,
        },
        my_role: 'owner',
      }),
      { status: 201, headers: { 'Content-Type': 'application/json' } },
    )
  }

  return new Response('not found', { status: 404 })
}

{
  const cloned = await cloneProject(42, { name: '园区光储-副本' })
  check(
    'cloneProject: POST /projects/42/clone 携带指定名称',
    lastRequest.method === 'POST'
      && lastRequest.url.endsWith('/projects/42/clone')
      && lastRequest.body?.name === '园区光储-副本',
  )
  check(
    'cloneProject: 响应映射为独立 Project(owner, active, 无历史版本)',
    cloned.id === 99
      && cloned.name === '园区光储-副本'
      && cloned.status === 'active'
      && cloned.role === 'owner'
      && cloned.current_version_id === null,
  )
}

{
  let caught = null
  try {
    await cloneProject(42, { name: '已存在项目' })
  } catch (err) {
    caught = err
  }
  check('cloneProject: 重名 409 原样抛出 ApiError', caught instanceof ApiError && caught.status === 409)
}

// 3. 中英文 i18n 键完整同步
const requiredKeys = [
  'ies.project.clone',
  'ies.project.clone_title',
  'ies.project.clone_hint',
  'ies.project.clone_default_name',
  'ies.project.clone_confirm_btn',
  'ies.project.clone_and_open',
  'ies.project.clone_ok',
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
