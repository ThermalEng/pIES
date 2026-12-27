/**
 * 错误信封定向测试：标准 {error} 透传；裸 {diagnostics} 走通用可见错误。
 *
 * 覆盖共享 toApiError 经公开方法（任务重试走 `src/features/tasks`
 * 公开入口，校验仍走聚合器模型家族）的行为：
 * 1. 真实形态的标准错误信封保留 status/code/message_key 与嵌套 diagnostics；
 * 2. 不再识别的裸 {diagnostics} 错误体不再伪造 VALIDATION-FAILED，走可见通用错误；
 * 3. 成功响应的 diagnostics 兄弟字段（validation/run 200）仍可用。
 * fetch 用桩代替；同时覆盖共享错误文案与 HTTP 状态参数插值。
 *
 * 运行（Docker，从仓库根执行；结束后删除自建镜像）：
 *   docker build --target build -f frontend/Dockerfile -t pies-error-envelope-build .
 *   docker run --rm pies-error-envelope-build sh -c '
 *     ./node_modules/.bin/esbuild tests/error-envelope.test.mjs --bundle --platform=node \
 *       --format=esm --define:import.meta.env.DEV=false --outfile=/tmp/error-envelope.mjs &&
 *     node /tmp/error-envelope.mjs'
 */

import catalog from '../../contracts/diagnostics/messages-1.0.0.json'
import { validateModel } from '../src/features/modeling/index.ts'
import { retryTask } from '../src/features/tasks/index.ts'
import { errorMessage, formatErrorTechnicalDetails, getLocale, initializeLocale, translate, translateError } from '../src/i18n/index.ts'
import { ApiError } from '../src/types.ts'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

// 主字典逐项消费共享双语文案，不能把 agent 提示展示给页面用户。
for (const [locale, source] of [['zh', 'zh-CN'], ['en', 'en-US']]) {
  const entries = Object.entries({ ...catalog.messages, ...catalog.fix_hints })
  const mismatches = entries.filter(([key, entry]) => translate(key, null, locale) !== entry[source])
  check(`${locale} 共享诊断与修复提示`, !mismatches.length, mismatches.map(([key]) => key).join(', '))
}

function envelope() {
  return {
    error: {
      code: 'TASK-STATE-001',
      message_key: 'ies.diag.task.state_conflict',
      severity: 'error',
      blocking: false,
      params: {
        task_id: 9,
        diagnostics: [{ code: 'D-1', message_key: 'ies.diag.inner', params: { n: 2 } }],
      },
      location: { object_type: 'task', object_id: 9 },
      fix_hint_key: '',
      ref_ids: ['r1'],
    },
  }
}

let mode = 'envelope'
globalThis.fetch = async (url, init = {}) => {
  const text = String(url)
  const method = String(init.method ?? 'GET').toUpperCase()
  if (method === 'POST' && text.includes('/tasks/9/retry')) {
    if (mode === 'bare') {
      return new Response(JSON.stringify({ diagnostics: [{ code: 'D-9' }] }), { status: 400 })
    }
    return new Response(JSON.stringify(envelope()), { status: 409 })
  }
  if (method === 'POST' && text.includes('/validation/run')) {
    return new Response(
      JSON.stringify({
        report: {
          blocks_submit: false,
          diagnostics: [{ code: 'V-1', message_key: 'ies.diag.v', params: {} }],
        },
      }),
      { status: 200 },
    )
  }
  return new Response('not found', { status: 404 })
}

async function expectApiError(promise) {
  try {
    await promise
  } catch (err) {
    return err
  }
  return null
}

// 1. 标准信封：status/code/message_key 与嵌套 diagnostics 全部保留。
{
  const err = await expectApiError(retryTask(7, 9))
  check('标准信封抛错', err !== null)
  check('状态码保留', err?.status === 409, `status=${err?.status}`)
  check('错误码保留', err?.code === 'TASK-STATE-001', `code=${err?.code}`)
  check('文案键保留', err?.message_key === 'ies.diag.task.state_conflict')
  check('嵌套诊断透传', err?.params?.diagnostics?.[0]?.code === 'D-1')
  check('定位透传', err?.location?.object_type === 'task')
}

// 2. 裸 {diagnostics}：不再伪造 VALIDATION-FAILED，走可见通用错误。
{
  mode = 'bare'
  const err = await expectApiError(retryTask(7, 9))
  check('裸错误体抛错', err !== null)
  check('不伪造 VALIDATION-FAILED', err?.code !== 'VALIDATION-FAILED', `code=${err?.code}`)
  check('通用错误码', err?.code === 'API-UNKNOWN', `code=${err?.code}`)
  check('通用文案键', err?.message_key === 'ies.error.unknown', `key=${err?.message_key}`)
  mode = 'envelope'
}

// 3. 成功响应的 diagnostics 仍可用。
{
  const result = await validateModel(7)
  check('校验结论可用', result.valid === true)
  check('成功诊断可用', result.diagnostics?.[0]?.code === 'V-1')
}

// 4. 错误展示与诊断渲染定向测试（有详情、聚合诊断、未知消息键且无详情）。
{
  // 4.1 有公开详情 (params.detail)
  const errDetail = new ApiError(400, {
    code: 'PROJ-FIN-001',
    message_key: 'ies.diag.param.invalid',
    severity: 'error',
    blocking: false,
    params: { detail: 'finance_types.pv.upfront_capex 必填且大于 0' },
  })
  check('有详情时展示公开具体详情', errorMessage(errDetail) === 'finance_types.pv.upfront_capex 必填且大于 0')

  // 4.2 聚合诊断 (params.diagnostics 多项，必须完整保留所有项，不丢失后续项)
  const errMultiDiag = new ApiError(422, {
    code: 'ASM-CHECK-FAILED',
    message_key: 'ies.diag.asm.check_failed',
    severity: 'error',
    blocking: true,
    params: {
      diagnostics: [
        { code: 'ASM-001', detail: '端口电压不匹配' },
        { code: 'ASM-002', detail: '母线频率越界' },
      ],
    },
  })
  const multiText = errorMessage(errMultiDiag)
  check('聚合诊断完整保留所有项', multiText.includes('端口电压不匹配') && multiText.includes('母线频率越界'), multiText)

  // 4.3 未知消息键且无详情：显示本地化通用提示及错误码，不显示原始键
  const errUnknown = new ApiError(400, {
    code: 'PLAN-VAR-999',
    message_key: 'custom.unregistered.error_key',
    severity: 'error',
    blocking: false,
    params: {},
  })
  const unknownText = errorMessage(errUnknown)
  check('未知消息键显示通用提示与错误码', unknownText === '操作失败 (PLAN-VAR-999)')
  check('不暴露原始消息键', !unknownText.includes('custom.unregistered.error_key'))

  // 4.4 模板含未替换占位符且无详情：不返回未替换占位符
  const errPlaceholder = new ApiError(400, {
    code: 'PARAM-001',
    message_key: 'ies.diag.param.invalid',
    severity: 'error',
    blocking: false,
    params: {},
  })
  const placeholderText = errorMessage(errPlaceholder)
  check('未替换占位符兜底通用提示', placeholderText === '操作失败 (PARAM-001)')
  check('不暴露占位符花括号', !placeholderText.includes('{detail}'))

  // 4.5 普通非 ApiError 异常可见且不伪造文案键
  check('普通异常可见且不伪造文案键', errorMessage(new Error('local failure')) === '未知错误:Error: local failure')
  for (const locale of ['zh', 'en']) {
    const message = translate('ies.error.http_exception', { status_code: 405 }, locale)
    check(`${locale} HTTP 状态码插值`, message.includes('405') && !message.includes('{status'))
  }
  const httpError = new ApiError(405, {
    code: 'API-REQ-003', message_key: 'ies.error.http_exception',
    severity: 'error', blocking: true,
    params: { status_code: 405, detail: 'Method Not Allowed' },
  })
  check('HTTP 异常信封优先显示真实状态码而非通用 detail',
    errorMessage(httpError) === '请求失败(HTTP 405)')

  // 4.6 R3 统一错误优先级：顶层 message_key 优先于裸 detail/raw_detail，聚合诊断优先翻译 message_key
  const withLocale = (locale, fn) => {
    const prev = getLocale()
    const prevDoc = globalThis.document
    const prevWin = globalThis.window
    globalThis.document = { documentElement: { lang: '' } }
    globalThis.window = { localStorage: { getItem: () => locale } }
    try {
      initializeLocale()
      return fn()
    } finally {
      globalThis.window = { localStorage: { getItem: () => prev } }
      initializeLocale()
      if (prevDoc === undefined) delete globalThis.document
      else globalThis.document = prevDoc
      if (prevWin === undefined) delete globalThis.window
      else globalThis.window = prevWin
    }
  }
  const planMissingFin = new ApiError(400, {
    code: 'PROJ-PLAN-002',
    message_key: 'ies.diag.planning.missing_finance_config',
    severity: 'error',
    blocking: false,
    params: { detail: '项目尚未生成 EffectiveFinanceConfig', raw_detail: '项目尚未生成 EffectiveFinanceConfig' },
  })
  check('R3 中文下顶层 message_key 优先于裸 detail',
    errorMessage(planMissingFin) === '保存规划配置前，请先为项目设置有效的财务配置',
    errorMessage(planMissingFin))
  withLocale('en', () => {
    check('R3 英文下 PROJ-PLAN-002 不泄露中文 raw_detail/detail',
      errorMessage(planMissingFin) === 'Set a valid financial configuration for the project before saving planning configuration.',
      errorMessage(planMissingFin))
    const aggErr = new ApiError(400, {
      code: 'FIN-001',
      message_key: 'ies.diag.param.invalid',
      severity: 'error',
      blocking: false,
      params: {
        detail: '原始聚合错误详情',
        diagnostics: [
          {
            code: 'PROJ-PLAN-002',
            message_key: 'ies.diag.planning.missing_finance_config',
            detail: '项目尚未生成 EffectiveFinanceConfig',
          },
        ],
      },
    })
    check('R3 聚合诊断优先翻译 message_key 而非原始 detail',
      errorMessage(aggErr) === 'PROJ-PLAN-002: Set a valid financial configuration for the project before saving planning configuration.',
      errorMessage(aggErr))
    check('R3 聚合错误的顶层 detail 仍可在技术详情中查看',
      formatErrorTechnicalDetails(aggErr)?.includes('detail=原始聚合错误详情'))
  })
  const techDetails = formatErrorTechnicalDetails(planMissingFin)
  check('R3 formatErrorTechnicalDetails 提取 code/detail/raw_detail/params',
    typeof techDetails === 'string'
      && techDetails.includes('code=PROJ-PLAN-002')
      && techDetails.includes('raw_detail=项目尚未生成 EffectiveFinanceConfig'),
    String(techDetails))
  check('R3 formatErrorTechnicalDetails 对非 ApiError 返回 null',
    formatErrorTechnicalDetails(new Error('plain')) === null)

  // 4.7 第三轮复查回归：expected_type 本地化、财务错误键无中文泄露、TASK-REQ-007 数组参数连接
  const errNonNegInt = new ApiError(400, {
    code: 'PROJ-FIN-001',
    message_key: 'ies.finance.error.invalid_type',
    severity: 'error',
    blocking: false,
    params: {
      field: 'income_tax.loss_carryforward_years',
      expected_type: 'nonnegative_integer',
      raw_detail: 'income_tax.loss_carryforward_years 必须为非负整数: -1',
    },
  })
  const errInvalidId = new ApiError(400, {
    code: 'PROJ-FIN-001',
    message_key: 'ies.finance.error.invalid_identifier',
    severity: 'error',
    blocking: false,
    params: {
      field: 'tax_categories.id',
      value: "'bad-ID'",
      raw_detail: "tax_categories.id: 必须为 lower_snake_case 且不含 '__': 'bad-ID'",
    },
  })
  const errInvalidChoice = new ApiError(400, {
    code: 'PROJ-FIN-001',
    message_key: 'ies.finance.error.invalid_choice',
    severity: 'error',
    blocking: false,
    params: {
      field: 'tax_categories.macrs_5y.depreciation.method',
      allowed: 'straight_line, schedule',
      actual: "'bad'",
      raw_detail: "tax_categories.macrs_5y.depreciation.method 必须为 'straight_line' 或 'schedule': 'bad'",
    },
  })
  const errFallbackField = new ApiError(400, {
    code: 'PROJ-FIN-001',
    message_key: 'ies.finance.error.validation_failed_field',
    severity: 'error',
    blocking: false,
    params: {
      field: 'income_tax.custom',
      raw_detail: '未映射的中文校验错误',
    },
  })
  const errNestedType = new ApiError(400, {
    code: 'PROJ-FIN-001',
    message_key: 'ies.diag.param.invalid',
    severity: 'error',
    blocking: false,
    params: {
      diagnostics: [
        {
          code: 'PROJ-FIN-001',
          message_key: 'ies.finance.error.invalid_type',
          params: { field: 'income_tax.loss_carryforward_years', expected_type: 'nonnegative_integer' },
        },
      ],
    },
  })
  const errGenCaps = new ApiError(400, {
    code: 'TASK-REQ-007',
    message_key: 'ies.diag.task.generator_missing_capabilities',
    severity: 'error',
    blocking: false,
    params: {
      generator: 'ies.generator.highs_milp@1.4.1',
      missing_capabilities: ['finance.income_tax_indefinite_loss', 'finance.income_tax_loss_limit'],
      fields: ['effective_finance.income_tax.loss_carryforward_indefinite', 'effective_finance.income_tax.loss_deduction_limit_ratio'],
    },
  })
  const errEvCaps = new ApiError(400, {
    code: 'TASK-REQ-007',
    message_key: 'ies.diag.task.evaluator_missing_capabilities',
    severity: 'error',
    blocking: false,
    params: {
      evaluator: 'ies.evaluator.finance@1.3.1',
      missing_capabilities: ['finance.income_tax_indefinite_loss', 'finance.income_tax_loss_limit'],
      fields: ['effective_finance.income_tax.loss_carryforward_indefinite', 'effective_finance.income_tax.loss_deduction_limit_ratio'],
    },
  })

  withLocale('zh', () => {
    const zhType = errorMessage(errNonNegInt)
    check('中文 expected_type 本地化为非负整数',
      zhType === 'income_tax.loss_carryforward_years 类型非法，预期 非负整数', zhType)
    const zhNested = errorMessage(errNestedType)
    check('中文嵌套诊断 expected_type 本地化',
      zhNested === 'PROJ-FIN-001: income_tax.loss_carryforward_years 类型非法，预期 非负整数', zhNested)
    const zhGen = errorMessage(errGenCaps)
    check('中文生成器缺能力提示包含插件与逗号分隔列表',
      zhGen.includes('ies.generator.highs_milp@1.4.1')
        && zhGen.includes('finance.income_tax_indefinite_loss, finance.income_tax_loss_limit')
        && zhGen.includes('effective_finance.income_tax.loss_carryforward_indefinite, effective_finance.income_tax.loss_deduction_limit_ratio'),
      zhGen)
    const zhEv = errorMessage(errEvCaps)
    check('中文评价器缺能力提示包含插件与逗号分隔列表',
      zhEv.includes('ies.evaluator.finance@1.3.1')
        && zhEv.includes('finance.income_tax_indefinite_loss, finance.income_tax_loss_limit'),
      zhEv)
  })

  const hasCJK = (s) => /[\u4e00-\u9fff]/.test(s)
  withLocale('en', () => {
    const enType = errorMessage(errNonNegInt)
    check('英文 expected_type 本地化为 non-negative integer',
      enType === 'Invalid type for income_tax.loss_carryforward_years, expected non-negative integer', enType)
    const enNested = errorMessage(errNestedType)
    check('英文嵌套诊断 expected_type 本地化',
      enNested === 'PROJ-FIN-001: Invalid type for income_tax.loss_carryforward_years, expected non-negative integer', enNested)
    const enId = errorMessage(errInvalidId)
    check('英文 invalid_identifier 无中文泄露',
      !hasCJK(enId) && enId.includes('tax_categories.id') && enId.includes("'bad-ID'"), enId)
    const enChoice = errorMessage(errInvalidChoice)
    check('英文 invalid_choice 无中文泄露',
      !hasCJK(enChoice) && enChoice.includes('straight_line, schedule') && enChoice.includes("'bad'"), enChoice)
    const enFallback = errorMessage(errFallbackField)
    check('英文 validation_failed_field 无中文泄露且技术详情保留 raw_detail',
      !hasCJK(enFallback)
        && enFallback.includes('income_tax.custom')
        && Boolean(formatErrorTechnicalDetails(errFallbackField)?.includes('raw_detail=未映射的中文校验错误')),
      enFallback)
    const enGen = errorMessage(errGenCaps)
    check('英文生成器缺能力提示无中文且数组用逗号空格连接',
      !hasCJK(enGen)
        && enGen.includes('ies.generator.highs_milp@1.4.1')
        && enGen.includes('finance.income_tax_indefinite_loss, finance.income_tax_loss_limit')
        && enGen.includes('effective_finance.income_tax.loss_carryforward_indefinite, effective_finance.income_tax.loss_deduction_limit_ratio'),
      enGen)
    const enEv = errorMessage(errEvCaps)
    check('英文评价器缺能力提示无中文且数组用逗号空格连接',
      !hasCJK(enEv)
        && enEv.includes('ies.evaluator.finance@1.3.1')
        && enEv.includes('finance.income_tax_indefinite_loss, finance.income_tax_loss_limit'),
      enEv)
  })

  // 4.8 第四轮复查回归：规划保存错误、未绑定财务预设、未安装插件提交提示（中英文与技术详情）
  const errPlanEmptyVars = new ApiError(400, {
    code: 'PROJ-PLAN-001',
    message_key: 'ies.diag.planning.empty_variables',
    severity: 'error',
    blocking: false,
    params: { raw_detail: '规划配置必须至少声明一个规划变量' },
    location: { object_type: 'planning_config', field: 'variables' },
  })
  const errPlanBadSense = new ApiError(400, {
    code: 'PROJ-PLAN-001',
    message_key: 'ies.diag.planning.invalid_objective_sense',
    severity: 'error',
    blocking: false,
    params: {
      field: 'objective.sense',
      allowed: 'minimize, maximize',
      actual: "'min'",
      raw_detail: "非法目标方向: 'min', 允许值 ('minimize', 'maximize')",
    },
    location: { object_type: 'planning_config', field: 'objective.sense' },
  })
  const errPlanFallback = new ApiError(400, {
    code: 'PROJ-PLAN-001',
    message_key: 'ies.diag.planning.invalid_config',
    severity: 'error',
    blocking: false,
    params: { raw_detail: '规划变量 lower_bound 不可为负, 实际 -5' },
  })
  const errProfileNotSet = new ApiError(400, {
    code: 'PROJ-FIN-002',
    message_key: 'ies.finance.error.profile_not_set',
    severity: 'error',
    blocking: false,
    params: { raw_detail: '项目未设置 Profile' },
  })
  const errPluginUnavailable = new ApiError(400, {
    code: 'TASK-REQ-007',
    message_key: 'ies.diag.task.plugin_unavailable',
    severity: 'error',
    blocking: false,
    params: {
      ref: 'ies.generator.highs_milp@1.4.1',
      install_status: 'not_installed',
    },
  })

  withLocale('zh', () => {
    check('R4 中文 empty_variables 主提示正确',
      errorMessage(errPlanEmptyVars) === '规划配置必须至少声明一个规划变量'
        && translateError(errPlanEmptyVars) === '规划配置必须至少声明一个规划变量',
      errorMessage(errPlanEmptyVars))
    const zhSense = errorMessage(errPlanBadSense)
    check('R4 中文 invalid_objective_sense 含允许值与实际值',
      zhSense.includes('minimize, maximize') && zhSense.includes("'min'"), zhSense)
    check('R4 中文 invalid_config 兜底提示正确',
      errorMessage(errPlanFallback) === '规划配置校验失败，请展开技术详情查看具体原因',
      errorMessage(errPlanFallback))
    check('R4 中文 profile_not_set 主提示正确',
      errorMessage(errProfileNotSet) === '请先为项目选择财务预设',
      errorMessage(errProfileNotSet))
    const zhPlugin = errorMessage(errPluginUnavailable)
    check('R4 中文 plugin_unavailable 主提示含插件引用 ref',
      zhPlugin.includes('ies.generator.highs_milp@1.4.1') && !zhPlugin.includes('操作失败'),
      zhPlugin)
  })

  withLocale('en', () => {
    const enEmpty = errorMessage(errPlanEmptyVars)
    check('R4 英文 empty_variables 无中文泄露',
      !hasCJK(enEmpty) && enEmpty === 'Planning configuration must declare at least one planning variable.'
        && translateError(errPlanEmptyVars) === enEmpty,
      enEmpty)
    const enSense = errorMessage(errPlanBadSense)
    check('R4 英文 invalid_objective_sense 无中文泄露且含参数',
      !hasCJK(enSense) && enSense.includes('minimize, maximize') && enSense.includes("'min'"),
      enSense)
    const enFallback = errorMessage(errPlanFallback)
    check('R4 英文 invalid_config 兜底无中文泄露且技术详情保留 raw_detail',
      !hasCJK(enFallback)
        && enFallback === 'Planning configuration validation failed; expand technical details for specifics.'
        && Boolean(formatErrorTechnicalDetails(errPlanFallback)?.includes('raw_detail=规划变量 lower_bound 不可为负, 实际 -5')),
      enFallback)
    const enProfile = errorMessage(errProfileNotSet)
    check('R4 英文 profile_not_set 无中文泄露且技术详情保留 raw_detail',
      !hasCJK(enProfile)
        && enProfile === 'Please select a financial profile for the project first.'
        && Boolean(formatErrorTechnicalDetails(errProfileNotSet)?.includes('raw_detail=项目未设置 Profile')),
      enProfile)
    const enPlugin = errorMessage(errPluginUnavailable)
    check('R4 英文 plugin_unavailable 主提示无中文泄露且含 ref',
      !hasCJK(enPlugin)
        && enPlugin.includes('ies.generator.highs_milp@1.4.1')
        && !enPlugin.includes('Operation failed')
        && Boolean(formatErrorTechnicalDetails(errPluginUnavailable)?.includes('"ref":"ies.generator.highs_milp@1.4.1"')),
      enPlugin)
  })
}

if (failures > 0) {
  console.log(`${failures} 项失败`)
  process.exitCode = 1
} else {
  console.log('全部通过')
}
