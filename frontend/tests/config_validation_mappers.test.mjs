/**
 * 计算配置/校验 feature 公开入口定向测试(无浏览器依赖)。
 *
 * 覆盖 `src/features/config` 与 `src/features/validation` 公开入口:
 * 1. 配置信封 {calculation_config, revision} 精确消费;
 * 2. 校验报告 {report, stored} 精确消费(blocks_submit 口径、诊断数组直通);
 * 3. 基准确认只消费 confirmed(确认人/时间声明备查, 不伪装诊断)。
 * 不测试畸形信封: 可信内部交接无运行时守卫, 缺席自然抛错, 不设重复校验。
 *
 * 纯 Node 环境(无浏览器/无 React): 用 esbuild 把公开入口打包为 CJS 后
 * 直接调用(与 tests/modeling_mappers.test.mjs 同一模式)。
 *
 * 运行(在 frontend 目录, Docker 内):
 *   npx esbuild src/features/config/index.ts --bundle --format=cjs \
 *     --outfile=/tmp/b1-config.cjs
 *   npx esbuild src/features/validation/index.ts --bundle --format=cjs \
 *     --outfile=/tmp/b1-validation.cjs
 *   node tests/config_validation_mappers.test.mjs
 */

import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

const cfg = require('/tmp/b1-config.cjs')
const val = require('/tmp/b1-validation.cjs')

// 1. 配置信封(13 字段 CalculationConfig)
{
  const body = {
    schema: 'ies.calculation-config',
    schema_version: '1.0.0',
    mode: 'planning',
    predictions: [],
    generator: 'ies.generator.highs_milp@1.1.0',
    solver: 'ies.solver.highs@1.16.1',
    algorithm: null,
    evaluators: [{ evaluator: 'ies.evaluator.finance@1.0.0', parameters: {} }],
    precision: 'medium',
    time_limit_seconds: 600,
    options: { generator: {}, solver: {} },
    seed: null,
    outputs: ['solution'],
  }
  const c = cfg.configFromServer({ calculation_config: body, revision: 3 }, 4)
  check('配置信封直读', c.project_id === 4 && c.revision === 3 && c.calculation_config === body)
  check('13字段evaluators透传', Array.isArray(c.calculation_config.evaluators) && c.calculation_config.evaluators.length === 1)
}

// 2. 校验报告
{
  const diag = {
    code: 'DATA-VAL-001',
    message_key: 'ies.diag.data.row',
    severity: 'blocking',
    blocking: true,
    params: {},
    location: null,
    fix_hint_key: '',
    ref_ids: [],
    occurred_at: '2026-10-16T10:00:00Z',
    source: 'validation',
    trace_id: '',
    project_id: '4',
    task_id: '',
    suppressed: false,
  }
  const blocked = val.validationResultFromServer({ report: { status: 'blocked', blocks_submit: true, diagnostics: [diag] }, stored: true })
  check('阻断口径', blocked.valid === false && blocked.diagnostics.length === 1 && blocked.diagnostics[0] === diag)
  const ok = val.validationResultFromServer({ report: { status: 'ok', blocks_submit: false, diagnostics: [] }, stored: true })
  check('通过口径', ok.valid === true && ok.diagnostics.length === 0)
}

// 3. 计算配置 YAML 双向编解码（表单 ↔ YAML，兼容 JSON 粘贴）
{
  const body = {
    schema: 'ies.calculation-config',
    schema_version: '1.0.0',
    mode: 'planning',
    predictions: [{ target: { instance: 'pv1', interface: 'power_out' }, algorithm: 'ies.predictor.naive@1.0.0', parameters: { horizon: 24 } }],
    generator: 'ies.generator.highs_milp@1.2.0',
    solver: 'ies.solver.highs@1.16.1',
    algorithm: null,
    evaluators: [{ evaluator: 'ies.evaluator.finance@1.1.0', parameters: {} }],
    precision: 'medium',
    time_limit_seconds: 600,
    options: { generator: { acceleration: { mode: 'on_demand_mutex' } }, solver: { threads: 2 } },
    seed: 42,
    outputs: ['solution', 'metrics'],
  }
  const draft = cfg.calcConfigDraftFromBody(body)
  const yamlText = cfg.calcConfigToYaml(draft)
  check('YAML 省略固定协议头', !yamlText.includes('schema:') && !yamlText.includes('schema_version:'))
  const parsed = cfg.calcConfigFromYaml(yamlText)
  check('YAML 往返解析成功', parsed.ok === true && parsed.unknownKeys.length === 0)
  check(
    'YAML 往返字段完整一致',
    parsed.ok
      && parsed.draft.mode === 'planning'
      && parsed.draft.precision === 'medium'
      && parsed.draft.timeLimit === '600'
      && parsed.draft.seed === '42'
      && parsed.draft.generator === 'ies.generator.highs_milp@1.2.0'
      && parsed.draft.solver === 'ies.solver.highs@1.16.1'
      && parsed.draft.outputs.join(',') === 'solution,metrics'
      && parsed.draft.options?.solver?.threads === 2
      && parsed.draft.predictions.length === 1
      && parsed.draft.evaluators.length === 1,
  )

  // 直接粘贴 JSON 兼容，且保留插件参数原始数值类型（不得套用财务 ratio/value-unit 字符串转换）
  const pluginParamBody = {
    ...body,
    options: {
      ...body.options,
      algorithm: { ratio: 0.5, limit: { value: 10, unit: 'kW' } },
    },
    predictions: [{ target: { instance: 'pv1', interface: 'power_out' }, algorithm: 'ies.predictor.naive@1.0.0', parameters: { ratio: 0.25 } }],
    evaluators: [{ evaluator: 'ies.evaluator.finance@1.1.0', parameters: { ratio: 0.1 } }],
  }
  const fromJson = cfg.calcConfigFromYaml(JSON.stringify(pluginParamBody))
  check('YAML 解析原生兼容 JSON 粘贴', fromJson.ok === true && fromJson.draft.solver === 'ies.solver.highs@1.16.1')
  check(
    '插件数值参数 ratio 与 value/unit 保留原始 number 类型',
    fromJson.ok
      && fromJson.draft.options?.algorithm?.ratio === 0.5
      && typeof fromJson.draft.options?.algorithm?.ratio === 'number'
      && fromJson.draft.options?.algorithm?.limit?.value === 10
      && typeof fromJson.draft.options?.algorithm?.limit?.value === 'number'
      && fromJson.draft.predictions[0]?.parameters?.ratio === 0.25
      && fromJson.draft.evaluators[0]?.parameters?.ratio === 0.1,
  )
  const roundtripPluginYaml = cfg.calcConfigFromYaml(cfg.calcConfigToYaml(fromJson.draft))
  check(
    '表单 -> YAML -> 表单往返不篡改插件数值参数类型',
    roundtripPluginYaml.ok
      && roundtripPluginYaml.draft.options?.algorithm?.ratio === 0.5
      && typeof roundtripPluginYaml.draft.options?.algorithm?.ratio === 'number',
  )

  // 非法语法 / 非映射根 / 字段类型错误 / 显式非当前协议头 / 未知顶层键识别
  const badSyntax = cfg.calcConfigFromYaml('mode: [unclosed')
  check('非法 YAML 语法报 syntax', badSyntax.ok === false && badSyntax.errorKind === 'syntax')
  const nonObj = cfg.calcConfigFromYaml('- solution')
  check('非映射根节点报 not_object', nonObj.ok === false && nonObj.errorKind === 'not_object')
  const badField = cfg.calcConfigFromYaml('mode: planning\noutputs: solution\n')
  check('outputs 非数组报 invalid_field', badField.ok === false && badField.errorKind === 'invalid_field' && badField.detail === 'outputs')
  const badSchema = cfg.calcConfigFromYaml('schema: ies.wrong\nmode: planning\n')
  check('显式非法 schema 报 invalid_protocol', badSchema.ok === false && badSchema.errorKind === 'invalid_protocol')
  const badVer = cfg.calcConfigFromYaml('schema_version: "9.9.9"\nmode: planning\n')
  check('显式非当前 schema_version 报 invalid_protocol', badVer.ok === false && badVer.errorKind === 'invalid_protocol')
  const extraKey = cfg.calcConfigFromYaml('mode: planning\nextra_flag: true\n')
  check('识别表单未展开未知顶层键', extraKey.ok === true && extraKey.unknownKeys.join(',') === 'extra_flag')
}

if (failures > 0) {
  console.error(`FAILURES: ${failures}`)
  process.exit(1)
}
console.log('ALL CONFIG/VALIDATION MAPPER CHECKS PASSED')
