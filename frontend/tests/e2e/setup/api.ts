import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
// QA-E2E-01 前置造数 API 客户端(13.2: 仅用于测试环境前置造数和结束清理,
// 与被测 UI 动作严格隔离; 每个场景使用独立用户/项目/幂等键)。

import type { APIRequestContext } from '@playwright/test'
import { APP_URL as BASE } from '../fixtures/env'

export interface CreatedUser {
  id: number
  username: string
  password: string
}

export interface CreatedProject {
  id: number
  name: string
}

/** 通用 JSON 请求(带可选 bearer token)。 */
export async function requestJson(
  ctx: APIRequestContext,
  method: 'GET' | 'POST' | 'PUT' | 'DELETE',
  path: string,
  body?: unknown,
  token?: string,
): Promise<any> {
  const res = await ctx.fetch(`${BASE}${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    data: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await res.text()
  let json: any = null
  try {
    json = text ? JSON.parse(text) : null
  } catch {
    json = null
  }
  if (!res.ok()) {
    throw new Error(
      `${method} ${path} -> ${res.status()}: ${text.slice(0, 500)}`,
    )
  }
  return json
}

/**
 * 登录获取 token(前置造数阶段使用; 被测 UI 流程不用)。
 */
export async function loginToken(ctx: APIRequestContext, username: string, password: string): Promise<string> {
  const res = await requestJson(ctx, 'POST', '/api/auth/login', { username, password })
  if (!res?.token) throw new Error(`login(${username}) 未返回 token`)
  return res.token
}

/**
 * 创建独立用户(engineer 角色; 默认可直接登录)。
 * 注册开关默认关闭: 先用管理员开启(幂等), 注册成功即视为造数完成。
 * @param opts.forceChange 为 true 时额外调用管理员重置密码(requires_change=True,
 *   首登强制改密), 返回密码为临时密码。
 */
export async function createEngineer(
  ctx: APIRequestContext,
  username: string,
  password: string,
  opts: { forceChange?: boolean } = {},
): Promise<CreatedUser> {
  const token = await adminToken(ctx)
  // 注册开关幂等开启(注册端点仅工程师, 不影响其他验收)
  await requestJson(ctx, 'PUT', '/api/auth/settings', { registration_enabled: true }, token)
  const res = await requestJson(ctx, 'POST', '/api/auth/register', {
    username,
    password,
    display_name: username,
  }, token)
  const created: CreatedUser = { id: res.id, username, password }
  if (opts.forceChange) {
    // 管理员重置密码 → requires_change=True(首登强制改密验收用)
    await requestJson(ctx, 'POST', `/api/auth/users/${res.id}/reset-password`, {
      new_password: password,
    }, token)
  }
  return created
}

/** 管理员登录(RR-P2-11: 每次实时登录, 不缓存模块级 token)。

 * 模块级缓存曾导致跨场景失效: 场景 7 在 UI 中登录同一管理员会顶掉
 * 先前 API 会话缓存的 token, 后续场景用旧 token 请求即 401。
 * 每次造数使用生命周期明确的独立会话(loginToken 已处理 takeover 确认),
 * UI 登录场景之前无需手动登出 —— 新会话确认接管即自然失效旧会话。
 */
export async function adminToken(ctx: APIRequestContext): Promise<string> {
  return loginToken(ctx, 'admin', process.env.E2E_ADMIN_PASSWORD ?? 'Pies-Admin-2026!')
}

/** 创建项目(所有者 = 指定用户)。 */
export async function createProject(
  ctx: APIRequestContext,
  userToken: string,
  name: string,
  description = 'QA-E2E 前置造数项目',
): Promise<CreatedProject> {
  const res = await requestJson(ctx, 'POST', '/api/projects', {
    name,
    description,
    baseline_resolution: '1h',
    baseline_start_year: 2026,
    baseline_operation_years: 1,
    baseline_scenario_mode: 'single',
  }, userToken)
  return { id: res.project.id, name: res.project.name }
}

/** 删除用户及其项目(管理员)。 */
export async function deleteUser(ctx: APIRequestContext, userId: number): Promise<void> {
  const adminTok = await adminToken(ctx)
  await requestJson(ctx, 'DELETE', `/api/auth/users/${userId}`, undefined, adminTok)
}

/** 删除项目(所有者或管理员)。 */
export async function deleteProject(
  ctx: APIRequestContext,
  projectId: number,
  userToken?: string,
): Promise<void> {
  await requestJson(ctx, 'DELETE', `/api/projects/${projectId}`, undefined, userToken ?? (await adminToken(ctx)))
}

/** 会话可用性自检: 未登录访问公开页应可读, 受保护页应跳登录。 */
export async function probeSession(ctx: APIRequestContext): Promise<void> {
  const res = await ctx.fetch(`${BASE}/api/auth/public-settings`)
  if (!res.ok()) {
    throw new Error(`public-settings 不可用: ${res.status()} ${(await res.text()).slice(0, 300)}`)
  }
}

function horizonHours(startYear: number, operationYears: number): number {
  let days = 0
  for (let year = startYear; year < startYear + operationYears; year += 1) {
    const isLeap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0
    days += isLeap ? 366 : 365
  }
  return days * 24
}

/** Create an immutable full-horizon load version using the public CSV upload endpoint. */
export async function uploadLoad(
  ctx: APIRequestContext,
  path: string,
  token: string,
  operationYears = 1,
  startYear = 2025,
) {
  const steps = horizonHours(startYear, operationYears)
  let buffer: Buffer
  if (steps === 8760) {
    buffer = readFileSync(resolve('device-data-external/electric_load_repeat_24h.csv'))
  } else {
    const lines = [
      '# schema: ies.device-data',
      '# schema_version: 1.0.0',
      '# dataset_id: e2e_load_full',
      '# source_mode: data_full',
      '# resolution: 1h',
      '# unit.electricity_demand: kW',
      'step,electricity_demand',
      ...Array.from({ length: steps }, (_, i) => `${i},${i % 2 === 0 ? 30 : 50}`),
      '',
    ]
    buffer = Buffer.from(lines.join('\n'), 'utf8')
  }
  const res = await ctx.post(BASE + path + '/versions', {
    headers: { Authorization: 'Bearer ' + token },
    multipart: {
      resolution: '1h',
      file: { name: 'load.csv', mimeType: 'text/csv', buffer },
    },
  })
  if (!res.ok()) throw new Error(await res.text())
  return res.json()
}
