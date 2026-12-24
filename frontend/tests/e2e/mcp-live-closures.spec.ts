// 1.5.0 真实 Docker 端到端 MCP 双闭环验收（零 mock 求解器、零 mock job_runner）：
// - 场景 A：通过标准 Streamable HTTP /api/mcp 从空白项目完成发现、8760 步数据上传与画像校验、
//   多能互补建模、配置与版本保存、全项目零阻断校验、真实 Docker MILP 求解、冻结渠道核对、
//   真实逐时序列读取、确定性四维评估及方案采纳/回填。
// - 场景 B：通过 MCP 编写最小零 SDK 评价器插件、无副作用静态校验、企业审批入库、真实 Docker
//   镜像构建与 --network=none 离线自检、install_local_artifact 成员安装启用、加入工程计算配置
//   并真实运行读取该插件产出的自描述评价报告。

import { test, expect } from '@playwright/test'
import type { APIRequestContext } from '@playwright/test'
import { strongPassword, uniqueName } from './fixtures'
import { adminToken, createEngineer, loginToken, requestJson } from './setup/api'

const APP_URL = process.env.E2E_APP_URL ?? 'http://web:80'

async function mcpRpc(
  request: APIRequestContext,
  token: string,
  method: string,
  params?: Record<string, unknown>,
  id: number | null = 1,
) {
  const payload: Record<string, unknown> = { jsonrpc: '2.0', method }
  if (id !== null) payload.id = id
  if (params !== undefined) payload.params = params
  const resp = await request.post(`${APP_URL}/api/mcp`, {
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/json, text/event-stream',
    },
    data: payload,
  })
  return resp
}

async function mcpCall(
  request: APIRequestContext,
  token: string,
  name: string,
  args: Record<string, unknown> = {},
  id = 1,
): Promise<{ isError: boolean; data: any }> {
  const resp = await mcpRpc(request, token, 'tools/call', { name, arguments: args }, id)
  expect(resp.status(), `tools/call ${name} HTTP status`).toBe(200)
  const body = await resp.json()
  expect(body.result, `tools/call ${name} JSON-RPC result: ${JSON.stringify(body)}`).toBeTruthy()
  const parsed = JSON.parse(body.result.content[0].text)
  if (!body.result.isError) expect(body.result.structuredContent).toEqual(parsed)
  return { isError: Boolean(body.result.isError), data: parsed }
}

// 固定园区夹具使用紧凑 JSON，分别记录 Unicode 字符与 UTF-8 字节。
function measureSummary(name: string, data: unknown, limit: number) {
  const json = JSON.stringify(data)
  const chars = Array.from(json).length
  console.log(name, { chars, bytes: Buffer.byteLength(json, 'utf8') })
  expect.soft(chars, name).toBeLessThanOrEqual(limit)
  return chars
}

async function issueMcpToken(
  request: APIRequestContext,
  sessionToken: string,
  name: string,
  allowTaskSubmission: boolean,
): Promise<{ id: number; plaintext: string }> {
  const created = await requestJson(
    request,
    'POST',
    '/api/auth/mcp-tokens',
    { name, expires_in_days: 30, allow_task_submission: allowTaskSubmission },
    sessionToken,
  )
  return { id: created.token.id as number, plaintext: created.plaintext_token as string }
}

async function pollTaskUntilTerminal(
  request: APIRequestContext,
  mcpToken: string,
  projectId: number,
  taskId: number,
  timeoutMs = 150_000,
): Promise<any> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const res = await mcpCall(request, mcpToken, 'get_task_detail', {
      project_id: projectId,
      task_id: taskId,
    })
    expect(res.isError).toBe(false)
    const status = res.data.task.status as string
    if (['completed', 'failed', 'cancelled', 'timed_out'].includes(status)) {
      return res.data.task
    }
    await new Promise((r) => setTimeout(r, 1500))
  }
  throw new Error(`Task ${taskId} did not finish within ${timeoutMs}ms`)
}

function build8760ElectricLoadCsv(): string {
  const lines = [
    '# schema: ies.device-data',
    '# schema_version: 1.0.0',
    '# dataset_id: mcp_live_elec_load',
    '# source_mode: data_repeat',
    '# resolution: 1h',
    '# unit.electricity_demand: kW',
    'step,electricity_demand',
  ]
  for (let step = 0; step < 8760; step++) {
    const hour = step % 24
    const kw = hour >= 8 && hour <= 20 ? 60 : 40
    lines.push(`${step},${kw}`)
  }
  return `${lines.join('\n')}\n`
}

function buildLiveEvaluatorPluginFiles(pluginId: string): Record<string, string> {
  const ref = `${pluginId}@1.0.0`
  const pluginYaml = [
    'schema: ies.algorithm-plugin',
    'schema_version: "1.0.0"',
    `plugin_id: ${pluginId}`,
    'version: "1.0.0"',
    'kind: evaluator',
    'name:',
    '  zh_cn: MCP 实测评价器',
    '  en_us: MCP Live Evaluator',
    'description: Minimal zero-SDK evaluator built and executed end-to-end via MCP.',
    'license: MPL-2.0',
    'compatibility:',
    '  pies: ">=1.5.0,<3.0.0"',
    'consumes:',
    '  - ies.engineering-solution@1.0.0',
    'produces:',
    '  - ies.evaluation-report@1.0.0',
    'outputs:',
    '  - metrics',
    'runtime:',
    '  language: python',
    '  python: "3.12"',
    '  entrypoint:',
    '    - python3',
    '    - evaluate.py',
    'parameters_schema:',
    '  type: object',
    '  additionalProperties: false',
    '  properties:',
    '    scale_factor:',
    '      type: number',
    '      exclusiveMinimum: 0',
    '      default: 2.0',
    'resources:',
    '  default:',
    '    cpu: 1',
    '    memory_mb: 256',
    '    timeout_seconds: 60',
    '    process_limit: 8',
    '  maximum:',
    '    cpu: 2',
    '    memory_mb: 512',
    '    timeout_seconds: 120',
    '    process_limit: 16',
    'tests:',
    '  - id: minimal',
    '    in: tests/minimal/in',
    '    expected: tests/minimal/expected',
    '',
  ].join('\n')

  const evaluatePy = `import json
import os
from pathlib import Path

PLUGIN_REF = ${JSON.stringify(ref)}

def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    sol = json.loads((work_in / "solution.json").read_text(encoding="utf-8"))
    params_path = work_in / "parameters.json"
    params = json.loads(params_path.read_text(encoding="utf-8")) if params_path.is_file() else {}
    scale = float(params.get("scale_factor", 2.0))

    raw_series = sol.get("series")
    series_count = len(raw_series) if isinstance(raw_series, dict) else 0

    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "evaluator": PLUGIN_REF,
        "title": "MCP Live Evaluator Report",
        "summary": f"Evaluated {series_count} engineering series (scale={scale})",
        "metrics": [
            {
                "id": "scaled_series_count",
                "label": "Scaled Series Count",
                "value": round(series_count * scale, 4),
                "unit": "1",
            }
        ],
        "charts": [],
        "tables": [],
    }
    (work_out / "evaluation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\\n",
        encoding="utf-8",
    )

if __name__ == "__main__":
    main()
`

  const minimalSolution = JSON.stringify({
    schema: 'ies.engineering-solution',
    schema_version: '1.0.0',
    solver_summary: {
      termination_reason: 'optimal',
      math_status: 'solved',
      has_feasible_solution: true,
      objective_value: 0,
      objective_unit: 'CNY',
      best_bound: 0,
      relative_gap: 0,
    },
    construction_units: [],
    system_series: {},
    series: {
      'grid.electricity_import': {
        instance_id: 'grid',
        variable_id: 'electricity_import',
        unit: 'kW',
        values: [10.0, 20.0],
      },
      'load.electricity_in': {
        instance_id: 'load',
        variable_id: 'electricity_in',
        unit: 'kW',
        values: [10.0, 20.0],
      },
    },
  })
  const minimalParams = JSON.stringify({ scale_factor: 2.0 })
  const minimalExpected = JSON.stringify(
    {
      schema: 'ies.evaluation-report',
      schema_version: '1.0.0',
      evaluator: ref,
      title: 'MCP Live Evaluator Report',
      summary: 'Evaluated 2 engineering series (scale=2.0)',
      metrics: [
        {
          id: 'scaled_series_count',
          label: 'Scaled Series Count',
          value: 4.0,
          unit: '1',
        },
      ],
      charts: [],
      tables: [],
    },
    null,
    2,
  )

  return {
    'plugin.yaml': pluginYaml,
    'evaluate.py': evaluatePy,
    'tests/minimal/in/solution.json': minimalSolution,
    'tests/minimal/in/parameters.json': minimalParams,
    'tests/minimal/expected/evaluation_report.json': `${minimalExpected}\n`,
  }
}

test.describe('1.5.0 真实 Docker MCP 计算与插件开发双闭环验收', () => {
  test('场景 A（真实 MCP 建模求解与结果追溯）+ 场景 B（真实插件构建自检、install_local_artifact 与并联评价）', async ({
    request,
  }) => {
    test.setTimeout(240_000)

    const username = uniqueName('mcp-live')
    const password = strongPassword('McpLive150')
    await createEngineer(request, username, password)
    const engSession = await loginToken(request, username, password)
    const admSession = await adminToken(request)

    const defaultCred = await issueMcpToken(request, engSession, 'Live Default', false)
    const computeCred = await issueMcpToken(request, engSession, 'Live Compute', true)

    let createdArtifactId: number | null = null
    try {
      // ------------------------------------------------------------------
      // 0. Streamable HTTP MCP 握手与工具发现
      // ------------------------------------------------------------------
      const initResp = await mcpRpc(request, defaultCred.plaintext, 'initialize', {
        protocolVersion: '2025-03-26',
        capabilities: {},
        clientInfo: { name: 'pies-live-closure-client', version: '1.0.0' },
      })
      expect(initResp.status()).toBe(200)
      const initJson = await initResp.json()
      expect(initJson.result.serverInfo.name).toBe('pIES')
      expect(initJson.result.serverInfo.version).toBe('2.0.0')

      const notifResp = await mcpRpc(
        request,
        defaultCred.plaintext,
        'notifications/initialized',
        undefined,
        null,
      )
      expect(notifResp.status()).toBe(202)

      const listToolsResp = await mcpRpc(request, defaultCred.plaintext, 'tools/list', {}, 2)
      const catalog = await listToolsResp.json()
      measureSummary('tools/list', catalog, 65000)
      const toolNames = catalog.result.tools.map((t: any) => t.name)
      expect(toolNames).toContain('install_local_artifact')
      expect(toolNames).toHaveLength(61)
      expect(toolNames).toEqual(expect.arrayContaining([
        'list_finance_templates', 'apply_finance_template',
      ]))
      expect(toolNames).not.toContain('update_project_exchange_rates')
      expect(toolNames).toContain('get_draft_command_schema')
      const commands = await mcpCall(request, defaultCred.plaintext, 'get_draft_command_schema')
      expect(commands.data.total).toBe(14)

      const devicesRes = await mcpCall(request, defaultCred.plaintext, 'list_enabled_devices', {}, 3)
      expect(devicesRes.isError).toBe(false)
      const pluginsRes = await mcpCall(request, defaultCred.plaintext, 'list_available_plugins', {}, 4)
      expect(pluginsRes.isError).toBe(false)

      const semantics = await mcpCall(request, defaultCred.plaintext, 'get_platform_semantics')
      expect(semantics.data.detail).toBe('summary')
      expect(devicesRes.data.count).toBe(11)
      const buckets = ['generators', 'solvers', 'algorithms', 'evaluators', 'data_generators']
      expect(buckets.flatMap(key => pluginsRes.data[key])).toHaveLength(9)
      expect(pluginsRes.data.data_generators).toContainEqual(
        expect.objectContaining({ ref: 'ies.data_generator.monthly_tou@1.0.0' }),
      )
      const discoveryChars = measureSummary('get_platform_semantics', semantics.data, 4000)
        + measureSummary('list_enabled_devices', devicesRes.data, 8000)
        + measureSummary('list_available_plugins', pluginsRes.data, 5000)
      expect.soft(discoveryChars).toBeLessThanOrEqual(17000)
      for (const key of buckets) {
        for (const item of pluginsRes.data[key]) {
          expect('name' in item).toBe(key === 'data_generators')
          expect(item).not.toHaveProperty('parameters_schema')
          expect(item).not.toHaveProperty('output_contract')
        }
      }

      const genRef = pluginsRes.data.generators.find((p: any) =>
        String(p.ref).startsWith('ies.generator.highs_milp@'),
      )?.ref as string
      const solverRef = pluginsRes.data.solvers.find((p: any) =>
        String(p.ref).startsWith('ies.solver.highs@'),
      )?.ref as string
      const finEvalRef = pluginsRes.data.evaluators.find((p: any) =>
        String(p.ref).startsWith('ies.evaluator.finance@'),
      )?.ref as string
      expect(genRef).toBeTruthy()
      expect(solverRef).toBeTruthy()
      expect(finEvalRef).toBeTruthy()

      const specOf = (keyword: string) => {
        const hit = (devicesRes.data.devices as any[]).find((it) => String(it.stable_id).includes(keyword))
        if (!hit) throw new Error(`Missing device prototype: ${keyword}`)
        return hit
      }

      // ------------------------------------------------------------------
      // 场景 A：经 MCP 从空白项目完成建模、数据上传、校验、真实求解与结果读取
      // ------------------------------------------------------------------
      const projRes = await mcpCall(request, defaultCred.plaintext, 'create_project', {
        name: uniqueName('MCP-Live-Solve'),
        currency: 'CNY',
        baseline_resolution: '1h',
        baseline_start_year: 2026,
        baseline_operation_years: 1,
        baseline_scenario_mode: 'single',
      })
      expect(projRes.isError, JSON.stringify(projRes.data)).toBe(false)
      const projectId = projRes.data.project.id as number

      const dsRes = await mcpCall(request, defaultCred.plaintext, 'create_dataset', {
        project_id: projectId,
        name: 'Live 8760 Electric Load',
      })
      expect(dsRes.isError).toBe(false)
      const datasetId = dsRes.data.dataset.id as number

      const uploadRes = await mcpCall(request, defaultCred.plaintext, 'upload_dataset_version', {
        project_id: projectId,
        dataset_id: datasetId,
        resolution: '1h',
        csv_text: build8760ElectricLoadCsv(),
        conversion_note: 'Live E2E synthetic 8760h load converted to kW',
      })
      expect(uploadRes.isError, JSON.stringify(uploadRes.data)).toBe(false)
      const versionNo = uploadRes.data.dataset_version.version_no as number
      const datasetVersionId = uploadRes.data.dataset_version.id as number

      const profileRes = await mcpCall(request, defaultCred.plaintext, 'get_dataset_profile', {
        project_id: projectId,
        dataset_id: datasetId,
        version_no: versionNo,
        column: 'electricity_demand',
        window: 'peak_day',
      })
      expect(profileRes.isError, JSON.stringify(profileRes.data)).toBe(false)
      expect(profileRes.data.columns?.length ?? 0).toBeGreaterThan(0)

      const devKeywords = [
        'grid_connection',
        'electric_load',
        'heat_pump',
        'heat_load',
        'electric_chiller',
        'cooling_load',
      ]
      const devName = (kw: string) => `MCP ${kw}`

      const cloneCommands: any[] = devKeywords.map((kw) => ({
        id: `live-clone-${kw}`,
        unit: 'model',
        type: 'model.clone_prototype',
        payload: {
          prototype_id: specOf(kw).stable_id,
          name: devName(kw),
          asset_origin: kw === 'grid_connection' ? 'existing' : 'new',
        },
      }))
      cloneCommands.push({
        id: 'live-clone-bat1',
        unit: 'model',
        type: 'model.clone_prototype',
        payload: {
          prototype_id: 'ies.device.battery',
          name: 'bat1',
          asset_origin: 'new',
          position: { x: 1, y: 1 },
        },
      })
      const cloneRes = await mcpCall(request, defaultCred.plaintext, 'update_project_draft', {
        project_id: projectId,
        commands: cloneCommands,
      })
      expect(cloneRes.isError, JSON.stringify(cloneRes.data)).toBe(false)

      const summary = await mcpCall(request, defaultCred.plaintext, 'get_project', {
        project_id: projectId,
      })
      expect(summary.isError, JSON.stringify(summary.data)).toBe(false)
      expect(summary.data.draft).not.toHaveProperty('content')
      expect(summary.data.draft.devices_summary).toHaveLength(cloneCommands.length)
      const grid = summary.data.draft.devices_summary.find((d: any) => d.name === devName('grid_connection'))
      expect(grid.ref).toBe('mcp_grid_connection')
      expect(grid.source_prototype).toBeTruthy()
      const projAfterClone = await mcpCall(request, defaultCred.plaintext, 'get_project', {
        detail: 'full',
        project_id: projectId,
      })
      expect(projAfterClone.isError, JSON.stringify(projAfterClone.data)).toBe(false)
      const clonedByName: Record<string, any> = {}
      for (const dev of projAfterClone.data.draft.content.model.devices as any[]) {
        clonedByName[dev.name] = dev
      }
      const portOf = (keyword: string, carrier: string, direction: string) => {
        const dev = clonedByName[devName(keyword)]
        const interfaces = (dev?.interfaces ?? {}) as Record<string, Record<string, any>>
        const found = Object.entries(interfaces).find(
          ([, spec]) => spec?.carrier === carrier && spec?.type === direction,
        )
        if (!found) throw new Error(`Missing port ${keyword}/${carrier}/${direction}`)
        return found[0]
      }
      const patchProps = (name: string, overrides: Record<string, number>) => {
        const curProps = { ...(clonedByName[name]?.properties ?? {}) }
        for (const [k, v] of Object.entries(overrides)) {
          curProps[k] = { ...curProps[k], value: v }
        }
        return curProps
      }

      const draftCommands: any[] = [
        {
          id: 'live-dev-grid_connection',
          unit: 'model',
          type: 'model.upsert_device',
          payload: {
            name: devName('grid_connection'),
            properties: patchProps(devName('grid_connection'), { max_import_power_kw: 5000 }),
            economics: {
              energy_tariffs: {
                electricity_import: {
                  direction: 'purchase',
                  tax_category: 'op_elec',
                  aggregation: 'integrate_positive',
                  pricing: { kind: 'constant', value: { value: '0.7', unit: 'CNY/kWh' } },
                },
              },
            },
          },
        },
        {
          id: 'live-dev-electric_load',
          unit: 'model',
          type: 'model.upsert_device',
          payload: {
            name: devName('electric_load'),
            predefined_interfaces: {
              ...(clonedByName[devName('electric_load')]?.predefined_interfaces ?? {}),
              electricity_demand: {
                mode: 'data_repeat',
                dataset_version_id: datasetVersionId,
                column: 'electricity_demand',
              },
            },
            economics: null,
          },
        },
        {
          id: 'live-dev-heat_pump',
          unit: 'model',
          type: 'model.upsert_device',
          payload: { name: devName('heat_pump'), economics: null },
        },
        {
          id: 'live-dev-electric_chiller',
          unit: 'model',
          type: 'model.upsert_device',
          payload: { name: devName('electric_chiller'), economics: null },
        },
        {
          id: 'live-dev-heat_load',
          unit: 'model',
          type: 'model.upsert_device',
          payload: {
            name: devName('heat_load'),
            predefined_interfaces: {
              ...(clonedByName[devName('heat_load')]?.predefined_interfaces ?? {}),
              heat_demand: { mode: 'constant', value: 30 },
            },
          },
        },
        {
          id: 'live-dev-cooling_load',
          unit: 'model',
          type: 'model.upsert_device',
          payload: {
            name: devName('cooling_load'),
            predefined_interfaces: {
              ...(clonedByName[devName('cooling_load')]?.predefined_interfaces ?? {}),
              cool_demand: { mode: 'constant', value: 20 },
            },
          },
        },
        {
          id: 'live-dev-bat1',
          unit: 'model',
          type: 'model.upsert_device',
          payload: {
            name: 'bat1',
            properties: patchProps('bat1', { capacity_kwh: 200, rated_power_kw: 100 }),
            economics: {
              construction: [
                {
                  id: 'battery_pack',
                  tax_category: 'cap_equip',
                  linear: [
                    { property: 'capacity_kwh', unit_cost: { value: '900', unit: 'CNY/kWh' } },
                  ],
                },
              ],
              maintenance: [
                {
                  id: 'annual_om',
                  kind: 'annual_constant',
                  tax_category: 'op_maint',
                  property: 'capacity_kwh',
                  unit_cost: { value: '18', unit: 'CNY/kWh/a' },
                },
              ],
            },
          },
        },
      ]

      const links: Array<[string, string, string, string]> = [
        ['grid_connection', 'electricity', 'electric_load', 'electricity'],
        ['grid_connection', 'electricity', 'heat_pump', 'electricity'],
        ['grid_connection', 'electricity', 'electric_chiller', 'electricity'],
        ['heat_pump', 'heat', 'heat_load', 'heat'],
        ['electric_chiller', 'cool', 'cooling_load', 'cool'],
      ]
      for (const [fromKw, fromCar, toKw, toCar] of links) {
        const from = devName(fromKw)
        const to = devName(toKw)
        const fromPort = portOf(fromKw, fromCar, 'out')
        const toPort = portOf(toKw, toCar, 'in')
        draftCommands.push({
          id: `live-conn-${fromKw}-${toKw}`,
          unit: 'model',
          type: 'model.upsert_connection',
          payload: {
            name: `${from}.${fromPort}->${to}.${toPort}`,
            from_device: from,
            from_port: fromPort,
            to_device: to,
            to_port: toPort,
          },
        })
      }

      draftCommands.push(
        {
          id: 'live-calc-patch',
          unit: 'config',
          type: 'config.patch',
          payload: {
            mode: 'planning',
            generator: genRef,
            solver: solverRef,
            time_axis: { resolution: '1h', start: '2026-01-01T00:00:00Z' },
          },
        },
      )

      const draftRes = await mcpCall(request, defaultCred.plaintext, 'update_project_draft', {
        project_id: projectId,
        commands: draftCommands,
      })
      expect(draftRes.isError, JSON.stringify(draftRes.data)).toBe(false)

      const profileId = `mcp_live_${Date.now().toString(36)}`
      const regProfRes = await mcpCall(request, defaultCred.plaintext, 'register_finance_profile', {
        finance_profile: {
          schema: 'ies.finance-profile',
          schema_version: '1.0.0',
          profile: {
            id: profileId,
            region: 'CN-North',
            currency: 'CNY',
            base_year: 2026,
            price_basis: 'tax_inclusive',
          },
          credit_pools: {},
          tax_categories: {
            cap_equip: {
              kind: 'capital',
              display_name: '设备购置',
              vat_rate: { value: '0', unit: '1' },
              deductible_ratio: { value: '1', unit: '1' },
              credit_pool: null,
              depreciation: {
                method: 'straight_line',
                life_years: 15,
                residual_ratio: { value: '0', unit: '1' },
                salvage_recovery: false,
              },
            },
            op_elec: {
              kind: 'operating',
              display_name: '电力购售',
              vat_rate: { value: '0', unit: '1' },
              deductible_ratio: { value: '1', unit: '1' },
              credit_pool: null,
              cit_included: true,
            },
            op_maint: {
              kind: 'operating',
              display_name: '运维服务',
              vat_rate: { value: '0', unit: '1' },
              deductible_ratio: { value: '1', unit: '1' },
              credit_pool: null,
              cit_included: true,
            },
          },
          surtaxes: {},
          income_tax: {
            enabled: false,
            rate: { value: '0.25', unit: '1' },
            loss_carryforward_years: 5,
            opening_losses: [],
          },
          net_cashflows: {},
          amounts: {},
          cash_movements: {},
          assets: {},
        },
      })
      expect(regProfRes.isError, JSON.stringify(regProfRes.data)).toBe(false)

      const bindProfRes = await mcpCall(
        request,
        defaultCred.plaintext,
        'set_project_finance_profile',
        { project_id: projectId, profile_ref: { id: profileId } },
      )
      expect(bindProfRes.isError, JSON.stringify(bindProfRes.data)).toBe(false)

      const planRes = await mcpCall(request, defaultCred.plaintext, 'save_project_planning_config', {
        project_id: projectId,
        planning_config: {
          objective: { sense: 'minimize', expression: '0' },
          variables: {
            cap: {
              device_ref: 'bat1',
              parameter: 'capacity_kwh',
              lower_bound: '0',
              upper_bound: '1000',
              unit: 'kWh',
            },
          },
          constraints: {},
        },
      })
      expect(planRes.isError, JSON.stringify(planRes.data)).toBe(false)

      const calcCfgRes = await mcpCall(
        request,
        defaultCred.plaintext,
        'save_project_calculation_config',
        {
          project_id: projectId,
          calculation_config: {
            schema: 'ies.calculation-config',
            schema_version: '1.0.0',
            mode: 'planning',
            generator: genRef,
            solver: solverRef,
            algorithm: null,
            evaluators: [{ evaluator: finEvalRef, parameters: {} }],
            precision: 'medium',
            time_limit_seconds: 120,
            options: {},
            seed: 42,
            outputs: ['solution', 'metrics'],
          },
        },
      )
      expect(calcCfgRes.isError, JSON.stringify(calcCfgRes.data)).toBe(false)
      const configRevisionA = calcCfgRes.data.revision as number

      const verRes = await mcpCall(request, defaultCred.plaintext, 'create_project_version', {
        project_id: projectId,
        name: 'MCP Live Baseline v1',
      })
      expect(verRes.isError, JSON.stringify(verRes.data)).toBe(false)
      const versionIdA = verRes.data.version.id as number
      const baseline = await mcpCall(request, defaultCred.plaintext, 'get_project', { project_id: projectId })
      expect(baseline.data.versions_summary.latest.id).toBe(versionIdA)
      expect(baseline.data.configs_status.calculation_config_revision).toBe(configRevisionA)
      measureSummary('get_project', baseline.data, 8000)

      const valRes = await mcpCall(request, defaultCred.plaintext, 'validate_project', {
        project_id: projectId,
      })
      expect(valRes.isError, JSON.stringify(valRes.data)).toBe(false)
      const blocking = (valRes.data.report.diagnostics as any[]).filter((d) => d.blocking)
      expect(blocking, JSON.stringify(blocking)).toEqual([])

      const evalInputs = {
        evaluation_years: 1,
        construction_period: 0,
        operation_years: 1,
        discount_rate: 0.08,
        construction_payments: [{ t: 0, ratio: 1 }],
      }
      const subARes = await mcpCall(request, computeCred.plaintext, 'submit_task', {
        project_id: projectId,
        task_type: 'optimization',
        config: { config_revision: configRevisionA },
        evaluation: evalInputs,
      })
      expect(subARes.isError, JSON.stringify(subARes.data)).toBe(false)
      const taskIdA = subARes.data.task.id as number

      const doneA = await pollTaskUntilTerminal(request, computeCred.plaintext, projectId, taskIdA)
      expect(doneA.status, JSON.stringify(doneA)).toBe('completed')
      expect(doneA.business_outcome).toBe('normal_completion')

      const inputsARes = await mcpCall(request, defaultCred.plaintext, 'get_task_inputs', {
        project_id: projectId,
        task_id: taskIdA,
      })
      expect(inputsARes.isError).toBe(false)
      const frozenEval = inputsARes.data.inputs.snapshot.evaluation
      expect(frozenEval.confirmation_channel).toBe('mcp_token')
      expect(frozenEval.mcp_token_id).toBe(computeCred.id)

      const resultSummary = await mcpCall(request, defaultCred.plaintext, 'get_task_result', {
        project_id: projectId,
        task_id: taskIdA,
      })
      expect(resultSummary.isError, JSON.stringify(resultSummary.data)).toBe(false)
      measureSummary('get_task_result', resultSummary.data, 12000)
      const brief = resultSummary.data.result
      expect(brief).not.toHaveProperty('financial_evaluation')
      expect(brief.financial_absence).toBeNull()
      expect(brief.hourly_refs_summary.rows).toBe(8760)
      expect(brief.hourly_refs_summary.series_ids).toContain('mcp_grid_connection.electricity_import')
      const resultARes = await mcpCall(request, defaultCred.plaintext, 'get_task_result', {
        detail: 'full',
        project_id: projectId,
        task_id: taskIdA,
      })
      expect(resultARes.isError, JSON.stringify(resultARes.data)).toBe(false)
      expect(resultARes.data.result.financial_evaluation).toBeTruthy()
      const fin = resultARes.data.result.financial_evaluation
      expect(brief.planning_solution).toEqual(resultARes.data.result.planning_solution)
      expect(brief.financial_summary).toMatchObject({
        npv: fin.evaluation.npv, irr: fin.evaluation.irr, irr_status: fin.evaluation.irr_status,
        construction_total: fin.construction_total, annual_fixed_om: fin.annual_fixed_om,
        comparison_mode: fin.comparison.mode, static_payback_unit: fin.evaluation.static_payback_unit ?? null,
        dynamic_payback_unit: fin.evaluation.dynamic_payback_unit ?? null,
        perspective_description: fin.perspective_description ?? null,
      })
      expect(brief.financial_summary.available_financial_sections).toHaveLength(15)
      const slice = await mcpCall(request, defaultCred.plaintext, 'get_task_result', {
        project_id: projectId, task_id: taskIdA, sections: ['selection'],
        financial_sections: ['comparison', 'evaluation'],
      })
      expect(slice.data.financial_sections).toEqual({ comparison: fin.comparison, evaluation: fin.evaluation })
      expect(slice.data.selection).toEqual(brief.selection)
      expect(slice.data).not.toHaveProperty('financial_evaluation')

      const seriesRes = await mcpCall(request, defaultCred.plaintext, 'get_task_result_series', {
        project_id: projectId,
        task_id: taskIdA,
        field: 'mcp_grid_connection.electricity_import',
        start: 0,
        limit: 24,
      })
      expect(seriesRes.isError, JSON.stringify(seriesRes.data)).toBe(false)
      expect(seriesRes.data.values.length).toBe(24)
      expect(seriesRes.data.values.every((v: unknown) => typeof v === 'number' && Number.isFinite(v))).toBe(true)

      const planningSol = resultARes.data.result.planning_solution
      expect(planningSol, JSON.stringify(resultARes.data.result)).toBeTruthy()
      const solutionIdA = planningSol.solution_id as number
      const plannedCap = (planningSol.params as any[]).find(
        (p) => p.device_ref === 'bat1' && p.parameter === 'capacity_kwh',
      )
      expect(plannedCap, JSON.stringify(planningSol.params)).toBeTruthy()
      expect(typeof plannedCap.value).toBe('number')
      expect(Number.isFinite(plannedCap.value)).toBe(true)

      // 默认凭证不可直接采纳方案，计算授权凭证可采纳并写入 mcp_token 渠道审计
      const deniedSel = await mcpCall(request, defaultCred.plaintext, 'select_task_result', {
        project_id: projectId,
        task_id: taskIdA,
        solution_id: solutionIdA,
        selection_type: 'adopt',
      })
      expect(deniedSel.isError).toBe(true)
      expect(deniedSel.data.error.code).toBe('PERM-DENIED-001')

      const selectRes = await mcpCall(request, computeCred.plaintext, 'select_task_result', {
        project_id: projectId,
        task_id: taskIdA,
        solution_id: solutionIdA,
        selection_type: 'adopt',
        reason: 'Live MCP E2E adopted optimal planning scheme',
      })
      expect(selectRes.isError, JSON.stringify(selectRes.data)).toBe(false)
      const selectionId = selectRes.data.selection.id as number
      const selAudit = await requestJson(
        request,
        'GET',
        `/api/admin/audit?entity_type=result_selections&entity_id=${selectionId}&action=result_selected`,
        undefined,
        admSession,
      )
      expect(selAudit.items.length, JSON.stringify(selAudit)).toBeGreaterThan(0)
      expect(selAudit.items[0].after.channel).toBe('mcp_token')
      expect(selAudit.items[0].after.mcp_token_id).toBe(computeCred.id)
      expect(selAudit.items[0].after.solution_id).toBe(solutionIdA)
      expect(selAudit.items[0].after.selection_type).toBe('adopt')

      // 默认凭证回填规划解参数派生新项目版本，并核对派生草稿中的 bat1.capacity_kwh 回填值
      const applyRes = await mcpCall(request, defaultCred.plaintext, 'apply_task_result', {
        project_id: projectId,
        task_id: taskIdA,
        solution_id: solutionIdA,
        name: 'MCP Live Applied v2',
      })
      expect(applyRes.isError, JSON.stringify(applyRes.data)).toBe(false)
      expect(applyRes.data.version.name).toBe('MCP Live Applied v2')
      expect(applyRes.data.version.reason).toBe('apply_result')
      expect(applyRes.data.version.parent_version_id).toBe(versionIdA)

      const projAfterApply = await mcpCall(request, defaultCred.plaintext, 'get_project', {
        detail: 'full',
        project_id: projectId,
      })
      expect(projAfterApply.isError, JSON.stringify(projAfterApply.data)).toBe(false)
      const batAfterApply = (projAfterApply.data.draft.content.model.devices as any[]).find(
        (d) => d.name === 'bat1',
      )
      expect(batAfterApply, JSON.stringify(projAfterApply.data.draft.content.model.devices)).toBeTruthy()
      expect(batAfterApply.properties.capacity_kwh.value).toBeCloseTo(plannedCap.value, 6)

      // ------------------------------------------------------------------
      // 场景 B：最小评价器插件静态校验 -> 企业审批入库 -> 真实 Docker 构建与断网自检
      //        -> install_local_artifact 安装启用 -> 并联加入工程计算并读取评价结果
      // ------------------------------------------------------------------
      const slug = `mcp_live_${Date.now().toString(36).slice(-6)}`
      const pluginId = `acme.evaluator.${slug}`
      const pluginRef = `${pluginId}@1.0.0`
      const pluginFiles = buildLiveEvaluatorPluginFiles(pluginId)

      // 1. 静态校验（无副作用）
      const valPlgRes = await mcpCall(request, defaultCred.plaintext, 'validate_plugin_package', {
        files: pluginFiles,
      })
      expect(valPlgRes.isError, JSON.stringify(valPlgRes.data)).toBe(false)
      expect(valPlgRes.data.valid, JSON.stringify(valPlgRes.data)).toBe(true)

      // 2. 开启本地审批，普通成员经 MCP 提交进入 pending（不构建）
      await requestJson(
        request,
        'PUT',
        '/api/ecosystem/settings',
        { market_mode: 'local', local_upload_requires_approval: true },
        admSession,
      )
      const impPlgRes = await mcpCall(request, defaultCred.plaintext, 'import_plugin_package', {
        files: pluginFiles,
      })
      expect(impPlgRes.isError, JSON.stringify(impPlgRes.data)).toBe(false)
      expect(impPlgRes.data.approval_status).toBe('pending')
      expect(impPlgRes.data.install_status).toBe('pending')
      createdArtifactId = impPlgRes.data.id as number

      // 未审批不可经 install_local_artifact 安装
      const blockedInstall = await mcpCall(request, defaultCred.plaintext, 'install_local_artifact', {
        artifact_id: createdArtifactId,
      })
      expect(blockedInstall.isError).toBe(true)

      // 3. 管理员审批触发真实 Docker 镜像构建与 --network=none 离线自检
      await requestJson(
        request,
        'POST',
        `/api/ecosystem/artifacts/${createdArtifactId}/approve`,
        undefined,
        admSession,
      )

      let builtArtifact: any = null
      const buildDeadline = Date.now() + 120_000
      while (Date.now() < buildDeadline) {
        const artRes = await mcpCall(request, defaultCred.plaintext, 'get_local_artifact', {
          artifact_id: createdArtifactId,
        })
        expect(artRes.isError).toBe(false)
        builtArtifact = artRes.data.artifact
        if (['ready', 'build_failed', 'disabled'].includes(builtArtifact.install_status)) {
          break
        }
        await new Promise((r) => setTimeout(r, 1500))
      }
      expect(builtArtifact?.install_status, JSON.stringify(builtArtifact)).toBe('ready')
      expect(builtArtifact?.diagnostics?.selftest).toBe('passed')

      // 4. 普通成员经 MCP install_local_artifact 安装并启用已就绪插件
      const installRes = await mcpCall(request, defaultCred.plaintext, 'install_local_artifact', {
        artifact_id: createdArtifactId,
      })
      expect(installRes.isError, JSON.stringify(installRes.data)).toBe(false)
      expect(installRes.data.artifact.installed).toBe(true)
      expect(installRes.data.artifact.enabled).toBe(true)

      const pluginsAfter = await mcpCall(request, defaultCred.plaintext, 'list_available_plugins')
      expect(pluginsAfter.isError).toBe(false)
      expect(
        (pluginsAfter.data.evaluators as any[]).some((item) => item.ref === pluginRef),
      ).toBe(true)

      // 5. 将新插件并联加入项目计算配置，真实求解并读取该插件评价报告
      const calcCfgBRes = await mcpCall(
        request,
        defaultCred.plaintext,
        'save_project_calculation_config',
        {
          project_id: projectId,
          calculation_config: {
            schema: 'ies.calculation-config',
            schema_version: '1.0.0',
            mode: 'planning',
            generator: genRef,
            solver: solverRef,
            algorithm: null,
            evaluators: [
              { evaluator: finEvalRef, parameters: {} },
              { evaluator: pluginRef, parameters: { scale_factor: 2.5 } },
            ],
            precision: 'medium',
            time_limit_seconds: 120,
            options: {},
            seed: 42,
            outputs: ['solution', 'metrics'],
          },
        },
      )
      expect(calcCfgBRes.isError, JSON.stringify(calcCfgBRes.data)).toBe(false)

      const subBRes = await mcpCall(request, computeCred.plaintext, 'submit_task', {
        project_id: projectId,
        task_type: 'optimization',
        config: { config_revision: calcCfgBRes.data.revision },
        evaluation: evalInputs,
      })
      expect(subBRes.isError, JSON.stringify(subBRes.data)).toBe(false)
      const taskIdB = subBRes.data.task.id as number

      const doneB = await pollTaskUntilTerminal(request, computeCred.plaintext, projectId, taskIdB)
      expect(doneB.status, JSON.stringify(doneB)).toBe('completed')
      expect(doneB.business_outcome).toBe('normal_completion')

      const resultBRes = await mcpCall(request, defaultCred.plaintext, 'get_task_result', {
        detail: 'full',
        project_id: projectId,
        task_id: taskIdB,
      })
      expect(resultBRes.isError, JSON.stringify(resultBRes.data)).toBe(false)
      const customReport = (resultBRes.data.result.evaluation_reports as any[]).find(
        (rep) => rep.evaluator === pluginRef,
      )
      expect(customReport, JSON.stringify(resultBRes.data.result.evaluation_reports)).toBeTruthy()
      expect(customReport.title).toBe('MCP Live Evaluator Report')
      expect(customReport.metrics[0].id).toBe('scaled_series_count')
      expect(customReport.metrics[0].value).toBeGreaterThan(0)
      const summaryB = await mcpCall(request, defaultCred.plaintext, 'get_task_result', {
        project_id: projectId, task_id: taskIdB,
      })
      expect(summaryB.data.result.selection.id).toBe(selectionId)
      expect(summaryB.data.result.evaluation_reports_catalog).toContainEqual({
        evaluator: pluginRef, title: customReport.title, summary: customReport.summary ?? null,
        metrics_count: customReport.metrics.length, charts_count: customReport.charts.length,
        tables_count: customReport.tables.length,
      })
    } finally {
      if (createdArtifactId !== null) {
        await requestJson(
          request,
          'POST',
          `/api/ecosystem/admin/artifacts/${createdArtifactId}/uninstall-image`,
          { force: true },
          admSession,
        ).catch(() => {})
      }
    }
  })
})
