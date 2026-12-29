// E5a 开放生态前端产品集成回归验收：
// 1. 管理员治理页(/custom?tab=admin): 正交模式切换(local × requires_approval)与待审批队列通过；
// 2. 统一页(/custom): 默认「我的创作/草稿」兼容、本地 .device.yaml 导入、切换「市场与已安装」完成成员安装；
// 3. 计算配置页(/projects/:id/config): 消费 /api/ecosystem/stage-catalog 与多评价器组装；
// 4. 在线市场三态与免登录 OTP 投稿向导 + ResultsPage 自描述评价报告与失败评价器重试。

import { OFFICIAL_GENERATOR, OFFICIAL_SOLVER } from './setup/assembly'
import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { adminToken, createEngineer, createProject, loginToken, requestJson } from './setup/api'

const ADMIN_PASS = process.env.E2E_ADMIN_PASSWORD ?? 'Pies-Admin-2026!'

function crc32(buf: Buffer): number {
  let crc = 0xffffffff
  for (let i = 0; i < buf.length; i += 1) {
    crc ^= buf[i]
    for (let j = 0; j < 8; j += 1) {
      crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0)
    }
  }
  return (crc ^ 0xffffffff) >>> 0
}

function buildStoredZip(filename: string, content: string): Buffer {
  return buildMultiFileStoredZip({ [filename]: content })
}

function buildMultiFileStoredZip(files: Record<string, string>): Buffer {
  const localParts: Buffer[] = []
  const centralParts: Buffer[] = []
  let offset = 0
  const entries = Object.entries(files)

  for (const [filename, content] of entries) {
    const nameBuf = Buffer.from(filename, 'utf8')
    const dataBuf = Buffer.from(content, 'utf8')
    const crc = crc32(dataBuf)

    const localHeader = Buffer.alloc(30 + nameBuf.length)
    localHeader.writeUInt32LE(0x04034b50, 0)
    localHeader.writeUInt16LE(20, 4)
    localHeader.writeUInt16LE(0, 6)
    localHeader.writeUInt16LE(0, 8)
    localHeader.writeUInt16LE(0, 10)
    localHeader.writeUInt16LE(0, 12)
    localHeader.writeUInt32LE(crc, 14)
    localHeader.writeUInt32LE(dataBuf.length, 18)
    localHeader.writeUInt32LE(dataBuf.length, 22)
    localHeader.writeUInt16LE(nameBuf.length, 26)
    localHeader.writeUInt16LE(0, 28)
    nameBuf.copy(localHeader, 30)

    const centralDir = Buffer.alloc(46 + nameBuf.length)
    centralDir.writeUInt32LE(0x02014b50, 0)
    centralDir.writeUInt16LE(20, 4)
    centralDir.writeUInt16LE(20, 6)
    centralDir.writeUInt16LE(0, 8)
    centralDir.writeUInt16LE(0, 10)
    centralDir.writeUInt16LE(0, 12)
    centralDir.writeUInt16LE(0, 14)
    centralDir.writeUInt32LE(crc, 16)
    centralDir.writeUInt32LE(dataBuf.length, 20)
    centralDir.writeUInt32LE(dataBuf.length, 24)
    centralDir.writeUInt16LE(nameBuf.length, 28)
    centralDir.writeUInt16LE(0, 30)
    centralDir.writeUInt16LE(0, 32)
    centralDir.writeUInt16LE(0, 34)
    centralDir.writeUInt16LE(0, 36)
    centralDir.writeUInt32LE(0, 38)
    centralDir.writeUInt32LE(offset, 42)
    nameBuf.copy(centralDir, 46)

    localParts.push(localHeader, dataBuf)
    centralParts.push(centralDir)
    offset += localHeader.length + dataBuf.length
  }

  const centralBuf = Buffer.concat(centralParts)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054b50, 0)
  eocd.writeUInt16LE(0, 4)
  eocd.writeUInt16LE(0, 6)
  eocd.writeUInt16LE(entries.length, 8)
  eocd.writeUInt16LE(entries.length, 10)
  eocd.writeUInt32LE(centralBuf.length, 12)
  eocd.writeUInt32LE(offset, 16)
  eocd.writeUInt16LE(0, 20)

  return Buffer.concat([...localParts, centralBuf, eocd])
}

function makeOfflineTestSolverZip(params: {
  pluginId: string
  version: string
  supportedProblemTypes: string[]
  supportedCapabilities: string[]
}): Buffer {
  const ref = `${params.pluginId}@${params.version}`
  const expectedSolution = JSON.stringify(
    {
      schema: 'ies.primal-solution',
      schema_version: '1.0.0',
      math_status: 'solved',
      termination_reason: 'optimal',
      has_feasible_solution: true,
      objective_value: 0.0,
      best_bound: 0.0,
      relative_gap: 0.0,
      column_count: 1,
      values: [0.0],
      receipt: {
        solver: ref,
        solve_domain: 'original',
        original_model_verified: true,
        solver_diagnostics: { mock: true },
      },
    },
    null,
    2,
  )
  const pluginYaml = `schema: ies.algorithm-plugin
schema_version: 1.0.0
plugin_id: ${params.pluginId}
version: ${params.version}
kind: solver
name:
  zh_cn: 测试求解器 ${params.pluginId}
  en_us: Test Solver ${params.pluginId}
description: Offline dependency-free E2E solver fixture for math_model UI checks.
license: MIT
compatibility:
  pies: '>=2.2.0,<3.0.0'
consumes: [ies.solver-bundle.mps@1.0.0]
produces: [ies.primal-solution@1.0.0]
math_model:
  supported_problem_types: [${params.supportedProblemTypes.join(', ')}]
  supported_capabilities: [${params.supportedCapabilities.join(', ')}]
runtime:
  entrypoint: [python3, solver.py]
  language: python
  python: '3.12'
parameters_schema:
  type: object
  additionalProperties: false
  properties: {}
resources:
  default: { cpu: 1, memory_mb: 256, timeout_seconds: 60, process_limit: 8 }
  maximum: { cpu: 2, memory_mb: 512, timeout_seconds: 120, process_limit: 16 }
tests:
  - id: minimal
    in: tests/minimal/in
    expected: tests/minimal/expected
extensions: {}
`
  const solverPy = `import json, os, pathlib
out_dir = pathlib.Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "primal_solution.json").write_text(${JSON.stringify(`${expectedSolution}\n`)}, encoding="utf-8")
`
  const bundleYaml = `schema: ies.solver-bundle
schema_version: "1.0.0"
bundle:
  generator: ${OFFICIAL_GENERATOR}
  contract: ies.solver-bundle.mps@1.0.0
math_model:
  problem_type: lp
  required_capabilities: [linear_objective, linear_constraints]
inputs:
  - path: input/problem.mps
    media_type: application/mps
outputs:
  - path: output/primal_solution.json
    media_type: application/json
    required: true
extensions: {}
`
  const minimalMps = `NAME          MINIMAL
ROWS
 N  OBJ
 G  R1
COLUMNS
    X0        OBJ       1.0
    X0        R1        1.0
RHS
    RHS1      R1        0.0
BOUNDS
 LO BND       X0        0.0
ENDATA
`
  return buildMultiFileStoredZip({
    'plugin.yaml': pluginYaml,
    'solver.py': solverPy,
    'tests/minimal/in/bundle/bundle.yaml': bundleYaml,
    'tests/minimal/in/bundle/input/problem.mps': minimalMps,
    'tests/minimal/in/parameters.json': '{}\n',
    'tests/minimal/in/request.json': '{"parameters": {}, "seed": 0, "time_limit_seconds": 30}\n',
    'tests/minimal/expected/primal_solution.json': `${expectedSolution}\n`,
  })
}

const makeCustomDeviceYaml = (deviceId: string): string => `schema: ies.device-model
schema_version: "1.0.0"
device:
  id: ${deviceId}
  names:
    zh-CN: E5a 测试负荷
    en-US: E5a Test Load
  category: load
  tier: generic
asset_origin: new
properties:
  rated_power_kw:
    value: 100
    unit: kW
    valid_range:
      minimum: 1
      maximum: 1000
interfaces:
  electric_in:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: null
equations:
  variables: {}
  relations: []
`

test.describe('E5a open ecosystem product integration', () => {
  test('enterprise local approval flow: upload -> admin approve -> member install -> config stage catalog', async ({
    browser,
    request,
  }) => {
    const slug = uniqueName('e5a-load').toLowerCase().replace(/[^a-z0-9_-]/g, '-').slice(0, 24)
    const deviceId = `acme.device.${slug}`
    const userName = uniqueName('e5a-eng')
    const userPass = strongPassword()
    const eng = await createEngineer(request, userName, userPass)
    const engToken = await loginToken(request, eng.username, eng.password)
    const project = await createProject(request, engToken, uniqueName('e5a-proj'))

    const adminCtx = await browser.newContext()
    const engCtx = await browser.newContext()
    const adminPage = await adminCtx.newPage()
    const engPage = await engCtx.newPage()
    try {
      // 1. 管理员开启 local + local_upload_requires_approval=true
      const adminSess = await createSession(adminPage, 'admin', ADMIN_PASS)
      await adminPage.getByRole('link', { name: /^扩展中心$|^Extensions$/i }).click()
      await expect(adminPage).toHaveURL(/\/custom$/)
      await adminPage.getByRole('tab', { name: /源与审批|Sources & Approval/i }).click()
      await expect(adminPage).toHaveURL(/\/custom\?tab=admin$/)
      await adminPage.locator('#eco-market-mode').selectOption('local')
      const approvalBox = adminPage.locator('#eco-approval-switch')
      if (!(await approvalBox.isChecked())) {
        await approvalBox.check()
      }
      await adminPage.getByRole('button', { name: /保存扩展设置|Save extension settings/i }).click()
      await expect(adminPage.getByText(/扩展设置已保存|Extension settings saved/i)).toBeVisible()

      // 2. 工程师在 /custom 默认「我的创作/草稿」页签导入 .device.yaml -> 待审批
      const engSess = await createSession(engPage, eng.username, eng.password)
      await engPage.getByRole('link', { name: /^扩展中心$|^Extensions$/i }).click()
      await expect(engPage).toHaveURL(/\/custom$/)
      await expect(engPage.getByRole('tab', { name: /我的创作\/草稿|My Creations/i })).toHaveAttribute('aria-selected', 'true')
      await engPage.goto('/custom?tab=admin')
      await expect(engPage.getByRole('tab', { name: /我的创作\/草稿|My Creations/i })).toHaveAttribute('aria-selected', 'true')
      await expect(engPage.getByRole('tab', { name: /源与审批|Sources & Approval/i })).toBeHidden()

      const [chooser] = await Promise.all([
        engPage.waitForEvent('filechooser'),
        engPage.getByText(/^(导入设备包|Import Package)$/i).click(),
      ])
      await chooser.setFiles({
        name: `${deviceId}.device.yaml`, mimeType: 'application/yaml', buffer: Buffer.from(makeCustomDeviceYaml(deviceId)),
      })
      await expect(engPage.locator('#ies-device-form-id')).toHaveValue(deviceId)
      await engPage.getByRole('button', { name: /发布信息|Release Info/i }).click()
      await engPage.locator('#ies-editor-rev').fill('3')
      await engPage.getByRole('button', { name: /说明文档|Documentation/i }).click()
      await engPage.locator('#ies-pkg-readme-editor').fill('# Local approval document')
      const saved = engPage.waitForResponse((res) => res.url().endsWith('/device-models/import-package'))
      await engPage.getByRole('button', { name: /保存到设备库|Save to Library/i }).click()
      const local = await (await saved).json()
      expect(local).toMatchObject({ stable_id: deviceId, version: '3', approval_status: 'pending' })
      await expect(engPage.getByRole('cell', { name: deviceId })).toBeVisible()

      // 3. 管理员处于联网模式，同 ID 远端 r99 不应参与本地 r3 审批详情。
      const marketRequests: string[] = []
      await adminPage.route('**/api/ecosystem/settings', async (route) => {
        const settings = await (await route.fetch()).json()
        await route.fulfill({ json: { ...settings, market_mode: 'online', market_index_url: 'https://market.example.org/index.json' } })
      })
      await adminPage.route('**/api/ecosystem/market/**', async (route) => {
        const url = route.request().url()
        marketRequests.push(url)
        const remote = {
          id: deviceId, kind: 'device_model', revision: 99, member_state: 'remote',
          name: { zh_cn: 'Remote r99', en_us: 'Remote r99' }, description: 'Remote description',
        }
        await route.fulfill({
          json: url.endsWith('/index')
            ? { items: [remote] }
            : { item: remote, docs: { readme_zh: 'Remote document' }, media: [], specs: {} },
        })
      })
      await adminPage.getByRole('button', { name: /刷新|Refresh/i }).click()
      const pendingRow = adminPage.locator(`[data-pending-artifact="${deviceId}"]`)
      await expect(pendingRow).toBeVisible()
      const detailHref = `/custom/artifacts/device_model/${deviceId}?from=admin&local_id=${local.id}`
      await pendingRow.getByRole('link', { name: /查看详情|View Detail/i }).click()
      await expect(adminPage).toHaveURL(detailHref)
      await expect(adminPage.getByRole('heading', { name: /E5a 测试负荷|E5a Test Load/ })).toBeVisible()
      await expect(adminPage.getByText('r3', { exact: true })).toBeVisible()
      await expect(adminPage.getByText('Local approval document', { exact: true })).toBeVisible()
      await expect(adminPage.getByText(/^(待审批|Pending approval)$/i)).toBeVisible()
      await adminPage.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
      await expect(adminPage.getByText('rated_power_kw', { exact: true })).toBeVisible()
      const download = adminPage.waitForEvent('download')
      await adminPage.getByRole('button', { name: /导出 \.device\.zip|Export \.device\.zip/i }).click()
      const zip = await download
      expect(zip.suggestedFilename()).toBe(`${deviceId}-r3.device.zip`)
      expect(await zip.failure()).toBeNull()
      expect(marketRequests).toEqual([])
      await adminPage.getByTestId('artifact-detail-back').click()
      await expect(adminPage).toHaveURL(/\/custom\?tab=admin$/)
      await pendingRow.getByRole('button', { name: /^通过$|^Approve$/i }).click()
      await expect(pendingRow).toBeHidden()
      const catalogRow = adminPage.locator(`[data-admin-artifact="${deviceId}"]`)
      await expect(catalogRow.getByTestId('admin-catalog-detail-link')).toHaveAttribute('href', detailHref)
      adminSess.assertNoErrors()

      // 4. 工程师在「市场与已安装」安装该设备模型
      await engPage.getByRole('tab', { name: /市场与已安装|Market & Installed/i }).click()
      await engPage.getByRole('button', { name: /刷新|Refresh/i }).click()
      const card = engPage.locator(`[data-artifact-key="device_model:${deviceId}"]`)
      await expect(card).toBeVisible()
      await card.getByRole('button', { name: /^安装$|^Install$/i }).click()
      await expect(card.getByText(/本地（已安装）|Local \(Installed\)/i)).toBeVisible()

      // 5. ConfigPage 消费 /api/ecosystem/stage-catalog 与多评价器面板
      await engPage.goto(`/projects/${project.id}/config`)
      await expect(engPage.locator('#calc-catalog-generator')).toBeVisible()
      await expect(engPage.locator('#calc-catalog-solver')).toBeVisible()
      await expect(engPage.locator('#calc-catalog-algorithm')).toBeVisible()
      engSess.assertNoErrors([{ method: 'GET', path: `/api/projects/${project.id}/config`, status: 404 }])

      // 同一管理员在本地下架设备后，切回市场不应再看到该设备的安装入口。
      await adminPage.unroute('**/api/ecosystem/settings')
      await adminPage.goto('/custom?tab=admin')
      await expect(adminPage).toHaveURL(/\/custom\?tab=admin$/)
      const marketTab = adminPage.getByRole('tab', { name: /市场与已安装|Market & Installed/i })
      const adminCard = adminPage.locator(`[data-artifact-key="device_model:${deviceId}"]`)
      await marketTab.click()
      await expect(adminCard).toBeVisible()
      await adminPage.getByRole('tab', { name: /源与审批|Sources & Approval/i }).click()
      await catalogRow.getByRole('button', { name: /卸载并清理镜像|Uninstall & clean image/i }).click()
      await expect(catalogRow.getByText(/^(已停用|Disabled)$/)).toBeVisible()
      await marketTab.click()
      await expect(adminPage.getByRole('button', { name: /^(刷新|Refresh)$/i })).toBeEnabled()
      await expect(adminCard).toHaveCount(0)
    } finally {
      await adminCtx.close()
      await engCtx.close()
      // 清理：恢复管理员默认配置（保持环境整洁）
      const tok = await adminToken(request)
      await requestJson(
        request,
        'PUT',
        '/api/ecosystem/settings',
        {
          market_mode: 'local',
          local_upload_requires_approval: true,
          pip_index_url: null,
          market_index_url: null,
          submission_gateway_url: null,
        },
        tok,
      )
    }
  })

  test('online market three-state + OTP submission wizard + results self-describing report', async ({
    page,
    request,
  }) => {
    const userName = uniqueName('e5a-mkt')
    const userPass = strongPassword()
    const eng = await createEngineer(request, userName, userPass)
    const engToken = await loginToken(request, eng.username, eng.password)
    const project = await createProject(request, engToken, uniqueName('e5a-mkt-proj'))

    let windInstalled = false
    await page.route('**/api/ecosystem/settings', async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          json: {
            market_mode: 'online',
            local_upload_requires_approval: false,
            pip_index_url: 'https://pypi.example.com/simple',
            market_index_url: 'https://market.example.com/index.json',
            submission_gateway_url: 'https://submit.example.com',
          },
        })
        return
      }
      await route.continue()
    })
    await page.route('**/api/ecosystem/artifacts', async (route) => {
      await route.fulfill({
        json: {
          items: windInstalled
            ? [
                {
                  id: 901,
                  kind: 'evaluator',
                  stable_id: 'acme.evaluator.carbon',
                  version: '1.0.0',
                  source_origin: 'market',
                  approval_status: 'approved',
                  install_status: 'ready',
                  enabled: true,
                  installed: false,
                  sha256: 'a'.repeat(64),
                  metadata: { names: { 'zh-CN': '碳排放评价器', 'en-US': 'Carbon Evaluator' } },
                  diagnostics: null,
                  created_at: '2026-11-28T00:00:00Z',
                },
              ]
            : [],
        },
      })
    })
    await page.route('**/api/ecosystem/market/index', async (route) => {
      await route.fulfill({
        json: {
          items: [
            {
              id: 'acme.evaluator.carbon',
              kind: 'evaluator',
              version: '1.0.0',
              name: { zh_cn: '碳排放评价器', en_us: 'Carbon Evaluator' },
              description: 'Carbon evaluation plugin',
              publisher: 'acme',
              maintainer_email: 'maintainer@acme.org',
              license: 'MIT',
              compatibility: { sdk: '>=1.0.0' },
              consumes: ['solution'],
              produces: ['report'],
              sha256: 'a'.repeat(64),
              size_bytes: 2048,
              member_state: windInstalled ? 'local_uninstalled' : 'remote',
              update_available: false,
            },
          ],
        },
      })
    })
    await page.route('**/api/ecosystem/market/install', async (route) => {
      windInstalled = true
      await route.fulfill({
        json: {
          artifact: {
            id: 901,
            kind: 'evaluator',
            stable_id: 'acme.evaluator.carbon',
            version: '1.0.0',
            source_origin: 'market',
            approval_status: 'approved',
            install_status: 'ready',
            enabled: true,
            installed: false,
            sha256: 'a'.repeat(64),
            metadata: {},
            diagnostics: null,
            created_at: '2026-11-28T00:00:00Z',
          },
          member_state: 'local_uninstalled',
        },
      })
    })
    let otpRequestBody: Record<string, unknown> | null = null
    await page.route('**/api/ecosystem/market/submit/otp-request', async (route) => {
      otpRequestBody = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>
      await route.fulfill({ json: { challenge_token: 'chal-123', expires_in: 600 } })
    })
    await page.route('**/api/ecosystem/market/submit/otp-verify', async (route) => {
      await route.fulfill({ json: { submission_token: 'sub-456', expires_in: 900 } })
    })
    let submittedMultipart = ''
    let submitCount = 0
    await page.route('**/api/ecosystem/market/submit', async (route) => {
      submitCount += 1
      submittedMultipart = (route.request().postDataBuffer() ?? Buffer.alloc(0)).toString('latin1')
      await route.fulfill({
        json: {
          pr_number: 42,
          pr_url: 'https://github.com/acme/market/pull/42',
          branch: 'submit/carbon',
          updated: submitCount > 1,
          duplicate: false,
        },
      })
    })

    const sess = await createSession(page, eng.username, eng.password)
    await page.getByRole('link', { name: /^扩展中心$|^Extensions$/i }).click()

    // Observe ZIP member encoding without changing the draft or the encoder's result.
    const zipProbe = await page.evaluateHandle(() => {
      const encode = TextEncoder.prototype.encode
      let count = 0
      TextEncoder.prototype.encode = function (input) {
        if (input === 'meta.yaml') count++
        return encode.call(this, input)
      }
      return { count: () => count, restore: () => { TextEncoder.prototype.encode = encode } }
    })
    const zipCount = () => zipProbe.evaluate(probe => probe.count())
    const personalId = 'user.0123456789ab.device.test_load'
    await page.getByTestId('pkg-toggle-yaml').click()
    await page.locator('#ies-custom-yaml').fill(makeCustomDeviceYaml(personalId))
    expect(await zipCount()).toBe(0)

    // OTP 投稿向导测试（前置公开邮箱知情勾选 + 创建 PR + 同版本更新 PR 反馈）
    await page.getByRole('button', { name: /投稿到公共市场|Submit to Public Market/i }).click()
    await page.getByPlaceholder('author@example.com').fill('dev@example.com')
    const sendOtpBtn = page.getByRole('button', { name: /发送验证码|Send OTP/i })
    await expect(sendOtpBtn).toBeDisabled()
    await page.locator('#sub-email-consent').check()
    await expect(sendOtpBtn).toBeEnabled()
    await sendOtpBtn.click()
    await expect.poll(() => otpRequestBody).toEqual({
      email: 'dev@example.com',
      public_email_consent: true,
    })
    await page.getByPlaceholder('6-digit OTP').fill('123456')
    await page.getByRole('button', { name: /验证凭证|Verify OTP/i }).click()
    const submitPr = page.getByRole('button', { name: /提交投稿 PR|Submit PR/i })
    await expect(submitPr).toBeVisible()
    // 包预览独立于授权，撤销同意应隐藏提交动作并保留包选择区。
    await page.locator('#sub-email-consent').uncheck()
    await expect(submitPr).toBeHidden()
    await expect(page.locator('#sub-kind')).toHaveValue('evaluator')
    // 修改邮箱后也必须重置勾选并重新验证
    await page.locator('#sub-email-consent').check()
    await page.getByPlaceholder('author@example.com').fill('dev2@example.com')
    await expect(page.locator('#sub-email-consent')).not.toBeChecked()
    await expect(sendOtpBtn).toBeDisabled()
    // 回到原邮箱重新勾选并验证后完成投稿与同版本更新
    await page.getByPlaceholder('author@example.com').fill('dev@example.com')
    await page.locator('#sub-email-consent').check()
    await sendOtpBtn.click()
    await page.getByPlaceholder('6-digit OTP').fill('123456')
    await page.getByRole('button', { name: /验证凭证|Verify OTP/i }).click()
    await expect(submitPr).toBeDisabled()
    await page.locator('#sub-file').setInputFiles({
      name: 'carbon.algorithm.zip',
      mimeType: 'application/zip',
      buffer: buildStoredZip(
        'plugin.yaml',
        [
          'schema: ies.algorithm-plugin',
          'schema_version: "1.0.0"',
          'kind: evaluator',
          'plugin_id: acme.evaluator.carbon',
          'version: "1.0.0"',
          'publisher: acme',
          'license: MIT',
        ].join('\n'),
      ),
    })
    await submitPr.click()
    await expect(page.getByText(/已创建公共市场 PR #42|Created public market PR #42/i)).toBeVisible()
    await expect(page.getByText('https://github.com/acme/market/pull/42')).toBeVisible()
    // 同版本再次提交 -> 展示更新原有 PR 提示
    await submitPr.click()
    await expect(page.getByText(/已更新原有公共市场 PR #42|Updated existing public market PR #42/i)).toBeVisible()
    expect(submittedMultipart).toMatch(/name="kind"[\r\n]+evaluator/)
    expect(submittedMultipart).toMatch(/name="submission_token"[\r\n]+sub-456/)
    expect(submittedMultipart).not.toMatch(/name="(artifact_id|publisher|version_or_revision|license|description|readme_markdown)"/)
    expect(submittedMultipart).toContain('filename="carbon.algorithm.zip"')
    expect(submittedMultipart).toContain('version: "1.0.0"')
    expect(submittedMultipart).toContain('plugin.yaml')
    expect(submittedMultipart).toContain('plugin_id: acme.evaluator.carbon')
    // 同一弹窗切回工作台，只改写公开发布包，个人草稿保留原 ID。
    expect(await zipCount()).toBe(0)
    await page.getByRole('button', { name: /当前设备包工作台|Current Workbench Package/i }).click()
    await expect.poll(zipCount).toBeGreaterThan(0)
    await zipProbe.evaluate(probe => probe.restore())
    await expect(submitPr).toBeDisabled()
    await page.locator('#sub-release-publisher').fill('green')
    await expect(page.getByRole('dialog').getByText('green.device.test_load', { exact: true })).toBeVisible()
    const posted = page.waitForResponse((res) => res.url().endsWith('/api/ecosystem/market/submit'))
    await submitPr.click()
    await posted
    expect(submittedMultipart).toMatch(/name="kind"[\r\n]+device_model/)
    expect(submittedMultipart).toContain('filename="green.device.test_load-r1.device.zip"')
    expect(submittedMultipart).toContain('green.device.test_load.device.yaml')
    expect(submittedMultipart).toContain('publisher: green')
    expect(submittedMultipart).not.toContain(personalId)
    await page.getByRole('dialog').getByRole('button', { name: /关闭|Close/i }).click()
    await expect(page.locator('#ies-custom-yaml')).toHaveValue(makeCustomDeviceYaml(personalId))

    // 在线市场三态: remote -> download -> local_uninstalled + 维护者邮箱展示
    await page.getByRole('tab', { name: /市场与已安装|Market & Installed/i }).click()
    await page.getByRole('tab', { name: /算法插件|Algorithm Plugins/i }).click()
    const mktCard = page.locator('[data-artifact-key="evaluator:acme.evaluator.carbon"]')
    const maintainerLink = mktCard.locator('[data-testid="catalog-maintainer-email"]')
    await expect(maintainerLink).toBeVisible()
    await expect(maintainerLink).toHaveAttribute('href', 'mailto:maintainer@acme.org')
    await expect(mktCard.getByText(/^远端$|^Remote$/i)).toBeVisible()
    await mktCard.getByRole('button', { name: /下载并安装|Download & Install/i }).click()
    await expect(mktCard.getByText(/本地（未安装）|Local \(Uninstalled\)/i)).toBeVisible()

    // ResultsPage 自描述评价报告与失败评价器重试按钮
    let retried = false
    const taskSummary = {
      id: 77,
      type: 'optimization',
      status: 'completed',
      business_outcome: 'normal_completion',
      priority: 0,
      calc_snapshot_id: 1,
      requested_by: eng.id,
      requested_at: '2026-11-28T00:00:00Z',
      attempt_count: 1,
      max_attempts: 3,
      idempotency_key: null,
      superseded_by_task_id: null,
      created_at: '2026-11-28T00:00:00Z',
      updated_at: '2026-11-28T00:01:00Z',
      result_available: true,
      summary: { attempt_no: 1, percent: 100, stage: 'done', queue_position: null },
      completed_at: '2026-11-28T00:01:00Z',
      latest_package_id: 770,
      latest_evidence_status: 'partial',
    }
    await page.route(`**/api/projects/${project.id}/tasks?*`, async (route) => {
      await route.fulfill({ json: { items: [taskSummary], next_cursor: null } })
    })
    await page.route(`**/api/projects/${project.id}/tasks`, async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({ json: { items: [taskSummary], next_cursor: null } })
        return
      }
      await route.continue()
    })
    await page.route(`**/api/projects/${project.id}/tasks/77`, async (route) => {
      await route.fulfill({
        json: {
          task: {
            ...taskSummary,
            calc_snapshot: null,
            attempts: [
              {
                id: 1,
                attempt_no: 1,
                status: 'succeeded',
                worker_id: 'w1',
                stop_reason: null,
                started_at: '2026-11-28T00:00:00Z',
                finished_at: '2026-11-28T00:01:00Z',
              },
            ],
            current_lease: null,
            progress: {
              attempt_no: 1,
              percent: 100,
              stage: 'done',
              detail: null,
              updated_at: '2026-11-28T00:01:00Z',
              source: 'worker',
            },
            diagnostics: [],
          },
        },
      })
    })
    await page.route(`**/api/projects/${project.id}/tasks/77/result`, async (route) => {
      await route.fulfill({
        json: {
          result: {
            task: { id: 77, type: 'optimization', status: 'completed', business_outcome: 'normal_completion', calc_snapshot_id: 1 },
            evidence_status: 'partial',
            evidence: { id: 770, status: 'partial', object_id: 1, attempt_id: 1, created_at: '2026-11-28T00:01:00Z' },
            metrics_summary: {
              'env.co2': { id: 'env.co2', value: 18.4, unit: 'tCO2' },
              'env.factor_version': { id: 'env.factor_version', value: 'obsolete-v0' },
              'rel.samples': { id: 'rel.samples', value: 4 },
            },
            solver_summary: null,
            financial_evaluation: null,
            financial_absence: 'evaluator_failed',
            planning_solution: null,
            snapshot_refs: null,
            hourly_refs: null,
            selection: null,
            evaluator_results: [
              {
                evaluator: 'acme.evaluator.carbon@1.0.0',
                status: 'failed',
                contract: 'ies.evaluation-report@1.0.0',
                error: { code: 'EVAL-TIMEOUT', message: 'timeout error' },
                attempt_id: 1,
                finished_at: '2026-11-28T00:01:00Z',
              },
              {
                evaluator: 'acme.evaluator.reliability@1.0.0',
                status: 'succeeded',
                contract: 'ies.evaluation-report@1.0.0',
                error: null,
                attempt_id: 1,
                finished_at: '2026-11-28T00:01:05Z',
              },
            ],
            evaluation_reports: [
              {
                evaluator: 'acme.evaluator.carbon@1.0.0',
                schema: 'ies.evaluation-report',
                schema_version: '1.0.0',
                title: 'Carbon Self-Describing Report',
                summary: 'Generated directly from schema output',
                metrics: [{ id: 'co2', label: 'CO2 Total', value: 18.4, unit: 'tCO2' }],
                charts: [
                  {
                    id: 'c1',
                    title: 'Monthly Carbon Chart',
                    chart_type: 'bar',
                    x_label: 'Month',
                    y_label: 'CO2',
                    y_unit: 'tCO2',
                    x_values: ['Jan', 'Feb'],
                    series: [{ id: 's1', label: 'Grid', values: [9.2, 9.2] }],
                  },
                ],
                tables: [
                  {
                    id: 't1',
                    title: 'Breakdown Table',
                    columns: [{ id: 'src', label: 'Source' }, { id: 'val', label: 'Value', unit: 'tCO2' }],
                    rows: [['Grid', 18.4]],
                  },
                ],
              },
              {
                evaluator: 'acme.evaluator.reliability@1.0.0',
                schema: 'ies.evaluation-report',
                schema_version: '1.0.0',
                title: { 'zh-CN': '供能可靠性报告', 'en-US': 'Reliability Self-Describing Report' },
                summary: { 'zh-CN': '供能可靠性分析', 'en-US': 'Supply reliability evaluation report' },
                metrics: [{ id: 'lpsp', label: { 'zh-CN': '缺电概率', 'en-US': 'LPSP' }, value: 0.0, unit: '%' }],
                charts: [{
                  id: 'service', chart_type: 'bar',
                  title: { 'zh-CN': '供能时长', 'en-US': 'Service hours' },
                  x_label: 'Day', y_label: 'Hours', x_values: ['Mon', 'Tue'],
                  series: [{ id: 's1', label: { 'zh-CN': '市电', 'en-US': 'Mains' }, values: [24, 24] }],
                }],
                tables: [{
                  id: 'detail', title: { 'zh-CN': '站点明细', 'en-US': 'Site details' },
                  columns: [{ id: 'site', label: { 'zh-CN': '站点名称', 'en-US': 'Site name' } }],
                  rows: [[{ 'zh-CN': '北区', 'en-US': 'North' }]],
                }],
              },
            ],
          },
        },
      })
    })
    await page.route(`**/api/projects/${project.id}/tasks/77/result/evaluators/retry`, async (route) => {
      retried = true
      await route.fulfill({
        json: {
          task: { ...taskSummary, id: 78, status: 'pending' },
          source_task_id: 77,
          evaluator: 'acme.evaluator.carbon@1.0.0',
          replayed: false,
          hint: null,
        },
      })
    })

    await page.goto(`/projects/${project.id}/results`)
    // 多评价器各自生成顶层动态页签, 不在概览页纵向堆叠报告正文
    const carbonTab = page.getByRole('tab', { name: 'Carbon Self-Describing Report' })
    const reliabilityTab = page.getByRole('tab', { name: '供能可靠性报告' })
    await expect(carbonTab).toBeVisible()
    await expect(reliabilityTab).toBeVisible()
    await expect(page.locator('[data-eval-report="acme.evaluator.carbon@1.0.0"]')).toHaveCount(0)
    await expect(page.locator('[data-eval-report="acme.evaluator.reliability@1.0.0"]')).toHaveCount(0)

    // 概览页重试失败评价器仍可直接触发
    await page.getByRole('button', { name: /重试评价器|Retry Evaluator/i }).click()
    await expect.poll(() => retried).toBe(true)
    await expect(page.getByText(/已提交评价器.*重试请求|Retry submitted for evaluator/i)).toBeVisible()

    // 概览页点击「查看报告」按钮直达第一个评价器动态页签
    await page.getByRole('button', { name: /查看报告|View report/i }).first().click()
    await expect(page).toHaveURL(/tab=eval%3Aacme\.evaluator\.carbon%401\.0\.0/)
    await expect(page.getByText('Generated directly from schema output')).toBeVisible()
    await expect(page.locator('[data-eval-report="acme.evaluator.carbon@1.0.0"] svg')).toBeVisible()
    await expect(page.getByRole('cell', { name: 'Grid' })).toBeVisible()
    await expect(page.locator('[data-eval-report="acme.evaluator.reliability@1.0.0"]')).toHaveCount(0)

    // 切换到第二个评价器动态页签: 仅渲染第二个评价器报告
    await reliabilityTab.click()
    await expect(page).toHaveURL(/tab=eval%3Aacme\.evaluator\.reliability%401\.0\.0/)
    const report = page.locator('[data-eval-report="acme.evaluator.reliability@1.0.0"]')
    for (const text of ['供能可靠性分析', '缺电概率', '供能时长', '站点明细', '站点名称', '北区']) {
      await expect(report).toContainText(text)
    }
    await page.getByRole('button', { name: /语言|Language/i }).click()
    await expect(page.getByRole('tab', { name: 'Reliability Self-Describing Report' })).toHaveAttribute('aria-selected', 'true')
    for (const text of ['LPSP', 'Service hours', 'Site details', 'Site name', 'North']) {
      await expect(report).toContainText(text)
    }
    await expect(report).not.toContainText('北区')
    await expect(page.getByText('Supply reliability evaluation report')).toBeVisible()
    await expect(page.locator('[data-eval-report="acme.evaluator.reliability@1.0.0"]')).toBeVisible()
    await expect(page.locator('[data-eval-report="acme.evaluator.carbon@1.0.0"]')).toHaveCount(0)

    // URL 直达评价器页签可正常恢复
    await page.reload()
    await expect(page.getByRole('tab', { name: 'Reliability Self-Describing Report' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    await expect(page.getByText('Supply reliability evaluation report')).toBeVisible()

    await page.getByRole('button', { name: /语言|Language/i }).click()
    await expect(reliabilityTab).toHaveAttribute('aria-selected', 'true')
    await page.getByRole('tab', { name: '工程与曲线' }).click()
    await expect(page.getByText(/所选任务无计算步曲线数据/)).toBeVisible()
    await expect(page.getByText(/排放因子版本|可靠性指标$|obsolete-v0/)).toHaveCount(0)

    // 访问不存在的评价器页签时平滑回落至总览页，不展示残留报告正文
    await page.goto(`/projects/${project.id}/results?tab=eval:acme.evaluator.missing@1.0.0`)
    await expect(page.getByRole('tab', { name: /总览|Overview/i })).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('[data-eval-report]')).toHaveCount(0)

    // 自定义生成器提供布尔与嵌套参数，官方 MILP 生成器的参数为空。
    const customGenerator = 'acme.generator.config_test@1.0.0'
    let capturedConfigPayload: Record<string, unknown> | null = null
    await page.route('**/api/ecosystem/stage-catalog', async (route) => {
      await route.fulfill({
        json: {
          generators: [
            {
              ref: customGenerator,
              kind: 'generator',
              source: 'ecosystem',
              modes: ['planning'],
              parameters_schema: {
                type: 'object',
                properties: {
                  tuning: { type: 'object', properties: { mode: { type: 'string' } } },
                  use_cache: { type: 'boolean', title: 'Use Cache', default: false },
                },
              },
            },
          ],
          solvers: [
            { ref: OFFICIAL_SOLVER, kind: 'solver', source: 'ecosystem', parameters_schema: {} },
          ],
          algorithms: [],
          data_generators: [],
          evaluators: [
            { ref: 'ies.evaluator.finance@1.2.0', kind: 'evaluator', source: 'ecosystem', parameters_schema: {} },
          ],
        },
      })
    })
    await page.route(`**/api/projects/${project.id}/config`, async (route) => {
      if (route.request().method() === 'PUT') {
        capturedConfigPayload = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>
        await route.fulfill({
          json: { calculation_config: capturedConfigPayload.calculation_config, revision: 1 },
        })
        return
      }
      await route.continue()
    })
    await page.goto(`/projects/${project.id}/config`)
    await page.locator('#calc-catalog-generator').selectOption(customGenerator)
    await page.locator('#calc-catalog-solver').selectOption(OFFICIAL_SOLVER)
    const cacheBox = page.locator('#calc-slot-generator-use_cache')
    await cacheBox.check()
    await page.locator('#calc-view-yaml').click()
    await expect(page.locator('#calc-yaml')).toHaveValue(/use_cache:\s*true/)
    await page.locator('#calc-view-form').click()
    await cacheBox.uncheck()
    await page.locator('#calc-view-yaml').click()
    await expect(page.locator('#calc-yaml')).toHaveValue(/use_cache:\s*false/)
    await page.locator('#calc-view-form').click()
    await expect(page.locator("#calc-catalog-predictor-instance")).toHaveCount(0)
    await page.locator('#calc-mode').fill('planning')
    await page.locator('#calc-precision').selectOption('medium')
    await page.locator('#calc-output-solution').check()
    await page.locator('#calc-output-metrics').check()
    // 用目录中的嵌套参数保留行内 JSON 校验和 YAML 双向同步覆盖。
    await page.getByRole('link', { name: '在 JSON 中编辑' }).click()
    const inlineJson = page.locator('#calc-slot-generator-tuning-json')
    await expect(inlineJson).toBeVisible()
    await expect(inlineJson).toBeFocused()
    await inlineJson.fill('{"mode":')
    await expect(page.locator('.ies-json-field-inline [role="alert"]')).toBeVisible()
    await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
    expect(capturedConfigPayload).toBeNull()
    await inlineJson.fill(JSON.stringify({ mode: 'adaptive' }))
    await expect(page.locator('.ies-json-field-inline [role="alert"]')).toHaveCount(0)
    // 切换至完整 YAML 文档：核对行内编辑实时同步，并在 YAML 中修改为 mode: off 切回表单同步
    await page.locator('#calc-view-yaml').click()
    const yamlEditor = page.locator('#calc-yaml')
    await expect(yamlEditor).toBeVisible()
    const yamlAfterInline = await yamlEditor.inputValue()
    expect(yamlAfterInline).toContain('mode: adaptive')
    await yamlEditor.fill(yamlAfterInline.replace('mode: adaptive', 'mode: off'))
    await page.locator('#calc-view-form').click()
    await page.getByRole('link', { name: '在 JSON 中编辑' }).click()
    expect(JSON.parse(await page.locator('#calc-slot-generator-tuning-json').inputValue())).toEqual({ mode: 'off' })
    await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
    await expect.poll(() => capturedConfigPayload).not.toBeNull()
    const savedCfg = (capturedConfigPayload as unknown as { calculation_config: Record<string, unknown> }).calculation_config
    expect(savedCfg).not.toHaveProperty("predictions")
    expect(Object.keys(savedCfg)).toHaveLength(12)
    expect(savedCfg.options).toEqual({ generator: { use_cache: false, tuning: { mode: 'off' } } })
    sess.assertNoErrors([{ method: 'GET', path: `/api/projects/${project.id}/config`, status: 404 }])
  })

  test('artifact level-2 detail page: overview, svg gallery zoom lightbox, changelog, specs & back link', async ({
    page,
    request,
  }) => {
    const userName = uniqueName('e5a-det')
    const userPass = strongPassword()
    const eng = await createEngineer(request, userName, userPass)
    const sess = await createSession(page, eng.username, eng.password)

    await page.goto('/custom?tab=market')
    await expect(page.getByRole('tab', { name: /市场与已安装|Market & Installed/i })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('tab', { name: /设备模型|Device Models/i })).toHaveAttribute('aria-selected', 'true')

    const hpCard = page.locator('[data-artifact-key="device_model:ies.device.heat_pump"]')
    await expect(hpCard).toBeVisible()
    await expect(page.locator('[data-artifact-key="solver:ies.solver.highs"]')).toHaveCount(0)
    await hpCard.getByTestId('artifact-detail-link').click()

    await expect(page).toHaveURL(/\/custom\/artifacts\/device_model\/ies\.device\.heat_pump$/)
    await expect(page.locator('.ies-eco-detail__id')).toHaveText('ies.device.heat_pump')

    // Overview SVG diagram loads & opens zoom lightbox
    const galleryImg = page.locator('.ies-eco-media-img').first()
    await expect(galleryImg).toBeVisible()
    await expect.poll(async () => galleryImg.evaluate((el: HTMLImageElement) => el.naturalWidth)).toBeGreaterThan(0)

    await page.locator('.ies-eco-media-card').first().click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(dialog.locator('.ies-eco-media-img--lightbox')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()

    // Changelog tab
    await page.getByRole('tab', { name: /近期更新|Recent Changes/i }).click()
    await expect(page.getByText(/Revision r2|修订 r2/i)).toBeVisible()

    // Specs tab
    await page.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
    await expect(page.getByRole('cell', { name: 'heat_out', exact: true })).toBeVisible()
    await expect(page.getByRole('cell', { name: 'cop', exact: true })).toBeVisible()

    // Back link preserves ?tab=market (models section)
    await page.getByTestId('artifact-detail-back').click()
    await expect(page).toHaveURL(/\/custom\?tab=market$/)
    await expect(page.getByRole('tab', { name: /市场与已安装|Market & Installed/i })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('tab', { name: /设备模型|Device Models/i })).toHaveAttribute('aria-selected', 'true')

    // P2-01 regression: grid_connection property_ref valid_range shows property name without [object Object]
    const gcCard = page.locator('[data-artifact-key="device_model:ies.device.grid_connection"]')
    await expect(gcCard).toBeVisible()
    await gcCard.getByTestId('artifact-detail-link').click()
    await expect(page).toHaveURL(/\/custom\/artifacts\/device_model\/ies\.device\.grid_connection$/)
    await page.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
    await expect(page.getByRole('cell', { name: '0 ~ max_import_power_kw', exact: true })).toBeVisible()
    await expect(page.locator('body')).not.toContainText('[object Object]')

    // Separate Plugins section: switch tab, filter by solver, inspect detail, and navigate back to ?tab=market&section=plugins
    await page.getByTestId('artifact-detail-back').click()
    await expect(page).toHaveURL(/\/custom\?tab=market$/)
    await page.getByRole('tab', { name: /算法插件|Algorithm Plugins/i }).click()
    await expect(page).toHaveURL(/\/custom\?tab=market&section=plugins$/)
    await expect(page.getByRole('tab', { name: /算法插件|Algorithm Plugins/i })).toHaveAttribute('aria-selected', 'true')
    await expect(hpCard).toHaveCount(0)
    const solverCard = page.locator('[data-artifact-key="solver:ies.solver.highs"]')
    const evalCard = page.locator('[data-artifact-key="evaluator:ies.evaluator.finance"]')
    await expect(solverCard).toBeVisible()
    await expect(evalCard).toBeVisible()
    await page.getByRole('button', { name: /^求解器$|^Solver$/i }).click()
    await expect(solverCard).toBeVisible()
    await expect(evalCard).toHaveCount(0)
    await solverCard.getByTestId('artifact-detail-link').click()
    await expect(page).toHaveURL(/\/custom\/artifacts\/solver\/ies\.solver\.highs$/)
    await page.getByTestId('artifact-detail-back').click()
    await expect(page).toHaveURL(/\/custom\?tab=market&section=plugins$/)
    await expect(page.getByRole('tab', { name: /算法插件|Algorithm Plugins/i })).toHaveAttribute('aria-selected', 'true')
    sess.assertNoErrors()
  })

  test('P1-01 regression: keep device docs/media and solver math_model isolated by displayed version', async ({
    page,
    request,
  }) => {
    const userName = uniqueName('e5a-ver')
    const userPass = strongPassword()
    const eng = await createEngineer(request, userName, userPass)
    const remoteSolver = {
      id: 'acme.solver.example', kind: 'solver', version: '2.0.0',
      name: { en_us: 'Remote solver' }, description: 'Remote solver without a declaration',
      publisher: 'acme', license: 'MIT', compatibility: { pies: '>=2.2.0,<3.0.0' },
      consumes: ['ies.solver-bundle.mps@1.0.0'], produces: ['ies.primal-solution@1.0.0'],
      sha256: 'b'.repeat(64), size_bytes: 1024,
    }
    const disabledSolver = {
      id: 702, kind: remoteSolver.kind, stable_id: remoteSolver.id, version: '1.0.0',
      ref: `${remoteSolver.id}@1.0.0`, source_origin: 'offline_import',
      approval_status: 'approved', install_status: 'disabled', installed: false, enabled: false,
      metadata: {
        math_model: { supported_problem_types: ['milp'], supported_capabilities: ['integer_vars'] },
      },
    }

    await page.route('**/api/ecosystem/settings', async (route) => {
      await route.fulfill({
        json: {
          market_mode: 'online',
          local_upload_requires_approval: false,
          pip_index_url: null,
          market_index_url: 'https://market.example.com/index.json',
          submission_gateway_url: null,
        },
      })
    })
    await page.route('**/api/ecosystem/artifacts', async (route) => {
      await route.fulfill({
        json: {
          items: [
            {
              id: 701,
              kind: 'device_model',
              stable_id: 'acme.device.boiler',
              version: '1',
              ref: 'acme.device.boiler@1',
              source_origin: 'offline_import',
              approval_status: 'approved',
              install_status: 'ready',
              uploaded_by: 1,
              approved_by: 1,
              approved_at: null,
              object_id: 'o1',
              metadata: { names: { 'zh-CN': '本地锅炉 r1', 'en-US': 'Local Boiler r1' }, license: 'BSD-3-Clause' },
              image_ref: null,
              diagnostics: null,
              installed: true,
              enabled: true,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
            },
            disabledSolver,
          ],
        },
      })
    })
    await page.route('**/api/ecosystem/artifacts/701/detail', async (route) => {
      await route.fulfill({
        json: {
          source: 'local',
          artifact: {
            id: 701,
            kind: 'device_model',
            stable_id: 'acme.device.boiler',
            version: '1',
            ref: 'acme.device.boiler@1',
            source_origin: 'offline_import',
            approval_status: 'approved',
            install_status: 'ready',
            uploaded_by: 1,
            approved_by: 1,
            approved_at: null,
            object_id: 'o1',
            metadata: { names: { 'zh-CN': '本地锅炉 r1', 'en-US': 'Local Boiler r1' } },
            image_ref: null,
            diagnostics: null,
            installed: true,
            enabled: true,
            created_at: null,
            updated_at: null,
          },
          docs: {},
          media: [],
          specs: { kind: 'device_model', properties: {}, interfaces: {} },
        },
      })
    })
    await page.route('**/api/ecosystem/market/index', async (route) => {
      await route.fulfill({
        json: {
          generated_at: '2026-12-12T00:00:00Z',
          market_index_url: 'https://market.example.com/index.json',
          items: [
            {
              id: 'acme.device.boiler',
              kind: 'device_model',
              revision: 2,
              name: { zh_cn: '远端锅炉 r2', en_us: 'Remote Boiler r2' },
              description: 'REMOTE_R2_DESC_SHOULD_NOT_APPEAR',
              publisher: 'REMOTE_R2_PUBLISHER',
              maintainer_email: 'r2-leak@acme.test',
              license: 'MIT',
              compatibility: { pies: '>=1.9.0,<3.0.0' },
              sha256: 'a'.repeat(64),
              size_bytes: 512,
              member_state: 'local_installed',
              local_artifact_id: 701,
              local_version: '1',
              update_available: true,
            },
            {
              ...remoteSolver, member_state: 'remote', local_artifact_id: disabledSolver.id,
              local_version: disabledSolver.version, update_available: true,
            },
          ],
        },
      })
    })
    await page.route('**/api/ecosystem/market/detail*', async (route) => {
      const url = new URL(route.request().url())
      if (url.searchParams.get('artifact_id') === remoteSolver.id) {
        await route.fulfill({
          json: {
            source: 'market', item: remoteSolver, local_artifact: disabledSolver, docs: {}, media: [],
            specs: { kind: 'solver', consumes: remoteSolver.consumes, produces: remoteSolver.produces },
          },
        })
        return
      }
      const ver = url.searchParams.get('version_or_revision')
      if (ver === '1') {
        await route.fulfill({ status: 404, json: { error: { code: 'ECO-MARKET-ARTIFACT-NOT-FOUND', message: 'not found' } } })
        return
      }
      await route.fulfill({
        json: {
          source: 'market',
          item: { id: 'acme.device.boiler', kind: 'device_model', version: '2', revision: 2, name: {}, description: 'REMOTE_R2', publisher: 'acme', license: 'MIT', compatibility: {}, consumes: [], produces: [], sha256: 'a'.repeat(64), size_bytes: 512 },
          local_artifact: null,
          docs: { readme_zh: 'REMOTE_R2_DOC_SHOULD_NOT_APPEAR' },
          media: [],
          specs: {},
        },
      })
    })

    const sess = await createSession(page, eng.username, eng.password)
    await page.goto('/custom/artifacts/device_model/acme.device.boiler')
    await expect(page.locator('.ies-eco-detail__id')).toHaveText('acme.device.boiler')
    await expect(page.locator('body')).not.toContainText('REMOTE_R2_DOC_SHOULD_NOT_APPEAR')
    await expect(page.locator('body')).not.toContainText('REMOTE_R2_DESC_SHOULD_NOT_APPEAR')
    await expect(page.locator('body')).not.toContainText('REMOTE_R2_PUBLISHER')
    await expect(page.locator('body')).not.toContainText('r2-leak@acme.test')

    // The remote solver has no math_model. Do not borrow the disabled local version's declaration.
    await page.goto('/custom?tab=market&section=plugins')
    const card = page.locator(`[data-artifact-key="solver:${remoteSolver.id}"]`)
    await expect(card).toContainText(remoteSolver.version)
    await expect(card.getByTestId('catalog-math-model')).toHaveCount(0)
    await card.getByTestId('artifact-detail-link').click()
    const header = page.locator('.ies-eco-detail__header')
    await expect(header).toContainText(remoteSolver.version)
    await expect(header).not.toContainText('MILP')
    await page.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
    await expect(page.getByText(remoteSolver.consumes[0], { exact: true }).first()).toBeVisible()
    await expect(page.getByTestId('artifact-detail-math-model')).toHaveCount(0)
    sess.assertNoErrors([{ method: 'GET', path: '/api/ecosystem/market/detail', status: 404 }])
  })

  test('2.2.0 math_model badges, detail specs, and ConfigPage pair compatibility & non-blocking sos1 warning', async ({
    page,
    request,
  }) => {
    test.setTimeout(180_000)
    const userName = uniqueName('e5a-math')
    const userPass = strongPassword()
    const eng = await createEngineer(request, userName, userPass)
    const engToken = await loginToken(request, eng.username, eng.password)
    const admToken = await adminToken(request)
    const project = await createProject(request, engToken, uniqueName('e5a-math-proj'))

    const slug = uniqueName('mm').toLowerCase().replace(/[^a-z0-9_]/g, '_').slice(0, 18)
    const noSos1Id = `acme.solver.nosos1_${slug}`
    const lpOnlyId = `acme.solver.lponly_${slug}`
    const uploadedArtifactIds: number[] = []

    const uploadAndInstallSolver = async (
      pluginId: string,
      supportedProblemTypes: string[],
      supportedCapabilities: string[],
    ): Promise<string> => {
      const zipBuf = makeOfflineTestSolverZip({
        pluginId,
        version: '1.0.0',
        supportedProblemTypes,
        supportedCapabilities,
      })
      const uploadResp = await request.post('/api/ecosystem/plugins/upload', {
        headers: { Authorization: `Bearer ${admToken}` },
        multipart: {
          file: {
            name: `${pluginId}-1.0.0.algorithm.zip`,
            mimeType: 'application/zip',
            buffer: zipBuf,
          },
          source_origin: 'local_upload',
        },
      })
      expect(uploadResp.status(), await uploadResp.text()).toBe(201)
      const uploaded = await uploadResp.json()
      const artId = uploaded.artifact?.id ?? uploaded.id
      expect(typeof artId).toBe('number')
      uploadedArtifactIds.push(artId)

      await expect
        .poll(
          async () => {
            const list = await requestJson(request, 'GET', '/api/ecosystem/artifacts', undefined, admToken)
            const row = (list.items as Array<Record<string, unknown>>).find((it) => it.id === artId)
            return row?.install_status
          },
          { timeout: 60_000, intervals: [500, 1000, 1500] },
        )
        .toBe('ready')

      await requestJson(request, 'POST', `/api/ecosystem/artifacts/${artId}/install`, undefined, engToken)
      return `${pluginId}@1.0.0`
    }

    try {
      const noSos1Ref = await uploadAndInstallSolver(
        noSos1Id,
        ['lp', 'milp'],
        ['linear_objective', 'linear_constraints', 'integer_vars', 'binary_vars'],
      )
      const lpOnlyRef = await uploadAndInstallSolver(
        lpOnlyId,
        ['lp'],
        ['linear_objective', 'linear_constraints'],
      )

      const sess = await createSession(page, eng.username, eng.password)

      // 1. CustomizationPage & ArtifactDetailPage render generator/solver math_model from real backend
      await page.goto('/custom?tab=market&section=plugins')
      const genCard = page.locator('[data-artifact-key="generator:ies.generator.milp"]')
      const solverCard = page.locator('[data-artifact-key="solver:ies.solver.highs"]')
      const evalCard = page.locator('[data-artifact-key="evaluator:ies.evaluator.finance"]')
      await expect(genCard).toBeVisible()
      await expect(solverCard).toBeVisible()
      await expect(evalCard).toBeVisible()

      const genCardMm = genCard.getByTestId('catalog-math-model')
      await expect(genCardMm).toBeVisible()
      await expect(genCardMm).toContainText('MILP')
      await expect(genCardMm).toContainText('linear_objective')
      await expect(genCardMm).toContainText('sos1')

      const solverCardMm = solverCard.getByTestId('catalog-math-model')
      await expect(solverCardMm).toBeVisible()
      await expect(solverCardMm).toContainText('LP')
      await expect(solverCardMm).toContainText('MILP')
      await expect(solverCardMm).toContainText('sos1')
      await expect(evalCard.getByTestId('catalog-math-model')).toHaveCount(0)

      // Generator detail page: header MILP badge + Specs tab math_model card
      await genCard.getByTestId('artifact-detail-link').click()
      await expect(page).toHaveURL(/\/custom\/artifacts\/generator\/ies\.generator\.milp$/)
      await expect(page.locator('.ies-eco-detail__header')).toContainText('MILP')
      await page.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
      const genDetailMm = page.getByTestId('artifact-detail-math-model')
      await expect(genDetailMm).toBeVisible()
      await expect(genDetailMm).toContainText('MILP')
      await expect(genDetailMm).toContainText('linear_objective')
      await expect(genDetailMm).toContainText('integer_vars')
      await expect(genDetailMm).toContainText('sos1')
      await expect(genDetailMm).toContainText(/仅在具体算例|Requested in the emitted bundle/i)

      // Back to plugins & inspect Solver detail page: header LP / MILP badge + Specs tab math_model card
      await page.getByTestId('artifact-detail-back').click()
      await expect(page).toHaveURL(/\/custom\?tab=market&section=plugins$/)
      await solverCard.getByTestId('artifact-detail-link').click()
      await expect(page).toHaveURL(/\/custom\/artifacts\/solver\/ies\.solver\.highs$/)
      await expect(page.locator('.ies-eco-detail__header')).toContainText('LP / MILP')
      await page.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
      const solDetailMm = page.getByTestId('artifact-detail-math-model')
      await expect(solDetailMm).toBeVisible()
      await expect(solDetailMm).toContainText('LP')
      await expect(solDetailMm).toContainText('MILP')
      await expect(solDetailMm).toContainText('sos1')

      // 2. ConfigPage: official pair compatible -> real save v1
      await page.goto(`/projects/${project.id}/config`)
      await page.locator('#calc-mode').fill('planning')
      await page.locator('#calc-catalog-generator').selectOption(OFFICIAL_GENERATOR)
      await page.locator('#calc-catalog-solver').selectOption(OFFICIAL_SOLVER)
      await page.locator('#calc-precision').selectOption('medium')
      await page.locator('#calc-output-solution').check()

      await expect(page.getByTestId('config-generator-math-model')).toContainText('MILP')
      await expect(page.getByTestId('config-generator-math-model')).toContainText('sos1')
      await expect(page.getByTestId('config-solver-math-model')).toContainText('LP')
      await expect(page.getByTestId('config-solver-math-model')).toContainText('MILP')
      await expect(page.getByTestId('config-solver-math-model')).toContainText('sos1')
      await expect(page.getByTestId('config-math-model-compatible')).toBeVisible()
      await expect(page.getByTestId('config-math-model-conditional-warning')).toHaveCount(0)
      await expect(page.getByTestId('config-math-model-incompatible')).toHaveCount(0)

      await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
      await expect(page.getByText(/已保存 revision v1|Saved revision v1/i).first()).toBeVisible({ timeout: 10_000 })

      // 3. ConfigPage: conditional capability (sos1) missing -> non-blocking warning, real save v2 succeeds & persists
      await page.locator('#calc-catalog-solver').selectOption(noSos1Ref)
      await expect(page.getByTestId('config-solver-math-model')).toContainText('MILP')
      await expect(page.getByTestId('config-solver-math-model')).not.toContainText('sos1')
      const condWarn = page.getByTestId('config-math-model-conditional-warning')
      await expect(condWarn).toBeVisible()
      await expect(condWarn).toContainText('sos1')
      await expect(page.getByTestId('config-math-model-compatible')).toHaveCount(0)
      await expect(page.getByTestId('config-math-model-incompatible')).toHaveCount(0)

      await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
      await expect(page.getByText(/已保存 revision v2|Saved revision v2/i).first()).toBeVisible({ timeout: 10_000 })
      await page.reload()
      await expect(page.locator('#calc-catalog-solver')).toHaveValue(noSos1Ref)
      await expect(page.getByTestId('config-math-model-conditional-warning')).toBeVisible()

      // 4. ConfigPage: incompatible math_model (MILP generator + LP-only solver) -> error alert, backend blocks save (422)
      await page.locator('#calc-catalog-solver').selectOption(lpOnlyRef)
      const incompatAlert = page.getByTestId('config-math-model-incompatible')
      await expect(incompatAlert).toBeVisible()
      await expect(incompatAlert).toContainText('MILP')
      await expect(incompatAlert).toContainText('LP')
      await expect(incompatAlert).toContainText('binary_vars')
      await expect(incompatAlert).toContainText('integer_vars')

      const saveResponse = page.waitForResponse((res) =>
        res.request().method() === 'PUT' && new URL(res.url()).pathname === `/api/projects/${project.id}/config`,
      )
      await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
      const rejected = await saveResponse
      expect(rejected.status()).toBe(422)
      expect((await rejected.json()).error.message_key).toBe('ies.diag.task.solver_math_model_incompatible')
      await expect(page.locator('#calc-catalog-solver')).toHaveAttribute('aria-invalid', 'true')
      await expect(page.locator('#calc-catalog-solver')).toHaveValue(lpOnlyRef)
      await expect(page.getByText(/当前 revision: v2|Current revision.*v2/i)).toBeVisible()

      sess.assertNoErrors([
        { method: 'GET', path: `/api/projects/${project.id}/config`, status: 404 },
        { method: 'PUT', path: `/api/projects/${project.id}/config`, status: 422, times: 1 },
      ])
    } finally {
      for (const artId of uploadedArtifactIds) {
        await request.post(`/api/ecosystem/admin/artifacts/${artId}/uninstall-image`, {
          headers: { Authorization: `Bearer ${admToken}` },
          data: { force: true },
        })
      }
    }
  })
})
