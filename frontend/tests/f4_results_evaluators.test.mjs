/**
 * F4 最小前端适配定向单测：并联评价器结果、报告块、新缺块语义与单评价器重试接口。
 */

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
globalThis.require = createRequire(import.meta.url)

const { createElement } = await import('react')
const { renderToStaticMarkup } = await import('react-dom/server')
const { retryEvaluator } = await import('../src/features/results/index.ts')
const { mapResultViewDtoToModel } = await import('../src/features/results/mappers.ts')
const { selectDefaultTaskId, selectEvidencePackage } = await import('../src/lib/taskSelection.ts')
const {
  EvaluationReportSection,
  FinancialAbsenceAlert,
  FinancialTabView,
  SealedFinancialCore,
  TaxDetailsTabView,
  buildAnnualOperationChartData,
  buildCashflowChartData,
  buildVatPoolChartData,
  financialIrrLabel,
  formatEvaluatorDetail,
  formatFinancialPerspective,
} = await import('../src/features/results/index.ts')
const { I18nProvider } = await import('../src/i18n/index.ts')
const { messagesEn } = await import('../src/i18n/messages_en.ts')
const { messagesZh } = await import('../src/i18n/messages_zh.ts')
const { resolveEvaluatorTabs } = await import('../src/features/results/chartMappers.ts')
const { isLocalizedTextMap, resolveLocalizedText } = await import('../src/shared/localizedText.ts')

const title = { 'zh-CN': '耗水量', 'en-US': 'Water use' }
for (const text of [title, { zh_cn: '耗水量', en_us: 'Water use' }]) {
  assert.equal(isLocalizedTextMap(text), true)
  assert.equal(resolveLocalizedText(text, 'en'), 'Water use')
  assert.equal(resolveLocalizedText(text, 'zh'), '耗水量')
}
assert.equal(resolveLocalizedText({ zh_cn: ' ', en_us: 'Demand' }, 'zh'), 'Demand')
assert.equal(resolveLocalizedText(null, 'en', 'fallback'), 'fallback')
for (const invalid of [{}, { zh_cn: ' ' }, { ...title, unit: 'm³' }, ['水']]) {
  assert.equal(isLocalizedTextMap(invalid), false)
}
const localizedReports = [
  { evaluator: 'example.water@1.0.0', title }, { evaluator: 'legacy', title: 'Legacy' }, { evaluator: 'untitled' },
]
const zhTabs = resolveEvaluatorTabs(localizedReports, 'zh')
const enTabs = resolveEvaluatorTabs(localizedReports, 'en')
assert.deepEqual(zhTabs.map(t => t.label), ['耗水量', 'Legacy', 'untitled'])
assert.deepEqual(enTabs.map(t => t.label), ['Water use', 'Legacy', 'untitled'])
assert.deepEqual(zhTabs.map(t => t.id), enTabs.map(t => t.id))
for (const key of ['env_card', 'co2', 'emission_boundary', 'factor_version', 'reliability_card', 'rel_note']) {
  for (const messages of [messagesZh, messagesEn]) assert.equal('ies.result.' + key in messages, false)
}

// 1. i18n keys exist in both zh & en for F4 config & results (including backend calc_config.py unsupported_* keys)
for (const key of [
  'ies.config.evaluators',
  'ies.config.unsupported_mode',
  'ies.config.unsupported_precision',
  'ies.config.unsupported_solver',
  'ies.config.unsupported_evaluators',
  'ies.config.unsupported_outputs',
  'ies.config.unsupported_generator',
  'ies.config.unsupported_algorithm',
  'ies.config.invalid_json_array',
  'ies.config.invalid_json_object',
  'ies.result.fin_absence_evaluators_empty',
  'ies.result.fin_absence_evaluator_failed',
  'ies.result.evaluators_title',
  'ies.result.evaluator_status_succeeded',
  'ies.result.evaluator_status_failed',
  'ies.result.evaluator_status_timed_out',
  'ies.result.evaluator_status_cancelled',
  'ies.result.evaluator_status_skipped',
  'ies.result.evaluator_retry_btn',
  'ies.result.evaluator_retry_ok',
]) {
  assert.ok(messagesZh[key], `missing zh key ${key}`)
  assert.ok(messagesEn[key], `missing en key ${key}`)
}
assert.equal(messagesZh['ies.config.convergence'], undefined)
assert.equal(messagesEn['ies.config.convergence'], undefined)

// 2. mapResultViewDtoToModel preserves evaluator_results & evaluation_reports
{
  const evaluator_results = [
    {
      evaluator: 'ies.evaluator.finance@1.0.0',
      status: 'failed',
      contract: 'ies.financial-evaluation@1.0.0',
      error: { code: 'EVAL-ERR-001', message: 'finance boom', detail: 'bad binding' },
      attempt_id: 12,
      finished_at: '2026-11-26T10:00:00Z',
    },
    {
      evaluator: 'acme.evaluator.carbon@1.0.0',
      status: 'succeeded',
      contract: 'ies.evaluation-report@1.0.0',
      error: null,
      attempt_id: 12,
      finished_at: '2026-11-26T10:00:01Z',
    },
  ]
  const evaluation_reports = [
    {
      evaluator: 'acme.evaluator.carbon@1.0.0',
      schema: 'ies.evaluation-report',
      schema_version: '1.0.0',
      title: 'Carbon Report',
      metrics: [{ id: 'co2', label: 'CO2', value: 12.5, unit: 'tCO2' }],
      charts: [],
      tables: [],
    },
  ]
  const model = mapResultViewDtoToModel({
    task: { id: 7, type: 'optimization', status: 'completed', business_outcome: 'normal_completion', calc_snapshot_id: 3 },
    evidence_status: 'available',
    evidence: { id: 26, status: 'partial', object_id: 99, attempt_id: 12, created_at: '2026-11-26T10:00:02Z' },
    metrics_summary: null,
    solver_summary: null,
    financial_evaluation: null,
    financial_absence: 'evaluator_failed',
    planning_solution: null,
    snapshot_refs: null,
    hourly_refs: null,
    selection: null,
    evaluator_results,
    evaluation_reports,
  })
  assert.deepEqual(model.evaluatorResults, evaluator_results)
  assert.deepEqual(model.evaluationReports, evaluation_reports)
  assert.equal(model.financialAbsence, 'evaluator_failed')
}

// 3. FinancialAbsenceAlert renders new absence reasons
for (const reason of ['evaluators_empty', 'evaluator_failed']) {
  const html = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(FinancialAbsenceAlert, { finAbsence: reason, outcome: 'normal_completion' }),
    ),
  )
  assert.ok(html.includes(messagesZh[`ies.result.fin_absence_${reason}`]), `missing rendered text for ${reason}`)
}

// 4. Single-evaluator retry API sends exact path & payload and handles child evaluator_retry response
{
  let captured = null
  globalThis.fetch = async (url, init = {}) => {
    captured = { url: String(url), method: init.method, body: JSON.parse(String(init.body)) }
    return new Response(
      JSON.stringify({
        task: {
          id: 42,
          type: 'evaluator_retry',
          status: 'queued',
          business_outcome: null,
          priority: 0,
          calc_snapshot_id: 3,
          requested_by: 1,
          requested_at: '2026-11-26T10:05:00Z',
          attempt_count: 0,
          max_attempts: 1,
          idempotency_key: 'eval-retry-7-abc-123',
          superseded_by_task_id: null,
          created_at: '2026-11-26T10:05:00Z',
          updated_at: '2026-11-26T10:05:00Z',
          result_available: false,
          summary: { attempt_no: 0, percent: 0, stage: 'queued', queue_position: 1 },
        },
        source_task_id: 7,
        evaluator: 'ies.evaluator.finance@1.0.0',
        replayed: false,
        hint: null,
      }),
      { status: 201 },
    )
  }
  const res = await retryEvaluator(5, 7, {
    evaluator: 'ies.evaluator.finance@1.0.0',
    idempotency_key: 'eval-retry-7-abc-123',
  })
  assert.equal(captured.url, '/api/projects/5/tasks/7/result/evaluators/retry')
  assert.equal(captured.method, 'POST')
  assert.deepEqual(captured.body, {
    evaluator: 'ies.evaluator.finance@1.0.0',
    idempotency_key: 'eval-retry-7-abc-123',
  })
  assert.equal(res.task.id, 42)
  assert.equal(res.task.type, 'evaluator_retry')
  assert.equal(res.task.project_id, 5)
  assert.equal(res.source_task_id, 7)
  assert.equal(res.evaluator, 'ies.evaluator.finance@1.0.0')
  assert.equal(res.replayed, false)
  assert.equal(res.hint, null)
}

// 6. Child evaluator_retry task never hijacks default pickedTaskId / evidence selection from source task
{
  const history = [
    { id: 7, type: 'optimization', completed_at: '2026-11-26T10:00:00Z' },
    { id: 42, type: 'evaluator_retry', completed_at: '2026-11-26T10:10:00Z' },
  ]
  const defaultWinnerId = selectDefaultTaskId(
    history.filter((tk) => tk.type === 'calc' || tk.type === 'optimization'),
  )
  assert.equal(defaultWinnerId, 7)
  const sourceDetail = {
    id: 7,
    type: 'optimization',
    status: 'completed',
    attempts: [{ attempt_no: 1, finished_at: '2026-11-26T10:00:00Z' }],
    evidence: [{ package_id: 26, status: 'available' }],
  }
  const retryDetail = {
    id: 42,
    type: 'evaluator_retry',
    status: 'completed',
    attempts: [{ attempt_no: 1, finished_at: '2026-11-26T10:10:00Z' }],
    evidence: [],
  }
  assert.deepEqual(selectEvidencePackage([sourceDetail], null), { taskId: 7, packageId: 26 })
  assert.deepEqual(selectEvidencePackage([sourceDetail, retryDetail], 7), { taskId: 7, packageId: 26 })
}

assert.equal(formatEvaluatorDetail(null), null)
assert.equal(formatEvaluatorDetail(''), null)
assert.equal(formatEvaluatorDetail('raw text'), 'raw text')
assert.equal(
  formatEvaluatorDetail({ exit_code: 1, termination_reason: 'failed' }),
  '{"exit_code":1,"termination_reason":"failed"}',
)

// 5. Partial nested financial blocks render safely without crashing or fabricating comparison.mode
{
  const partialFin = {
    evaluation: { rows: [{}] },
    annual_operation: [{}],
    payments_applied: [{}],
    net_cashflows: [{}],
    monthly_demand: [{}],
    cost_items: [{}],
    amounts: [{ axis: 'scalar', unit: 'CNY', values: [] }],
    assets: [{ book_values: [] }],
    tax_cash: {
      vat: [{}],
      income: [{}],
      depreciation: [{}],
    },
    comparison: {},
  }
  for (const [label, finCandidate] of [
    ['empty', {}],
    ['partial', partialFin],
  ]) {
    const coreHtml = renderToStaticMarkup(
      createElement(
        I18nProvider,
        null,
        createElement(SealedFinancialCore, { fin: finCandidate }),
      ),
    )
    if (label === 'empty') {
      assert.equal(coreHtml, '')
    } else {
      assert.ok(!coreHtml.includes('fin_pb_undefined'), 'missing payback status must not leak undefined i18n key')
    }
    assert.deepEqual(buildCashflowChartData({}), { categories: [], bars: [], lines: [] })
    assert.doesNotThrow(() => buildCashflowChartData(finCandidate))
    assert.doesNotThrow(() => buildAnnualOperationChartData(finCandidate))
    assert.doesNotThrow(() => buildVatPoolChartData(finCandidate))

    const finHtml = renderToStaticMarkup(
      createElement(
        I18nProvider,
        null,
        createElement(FinancialTabView, {
          fin: finCandidate,
          finAbsence: null,
          outcome: 'normal_completion',
          metrics: null,
          currency: 'CNY',
          onOpenDetail: () => {},
        }),
      ),
    )
    assert.ok(finHtml.length > 0)
    assert.ok(finHtml.includes('—'), 'missing comparison.mode must render explicit absence marker')
    assert.ok(!finHtml.includes('absolute'), 'missing comparison.mode must not default to absolute')

    const taxHtml = renderToStaticMarkup(
      createElement(
        I18nProvider,
        null,
        createElement(TaxDetailsTabView, {
          fin: finCandidate,
          finAbsence: null,
          outcome: 'normal_completion',
          onOpenDetail: () => {},
        }),
      ),
    )
    assert.ok(taxHtml.length > 0)
  }
}

// 6. E5a generic EvaluationReportSection renders summary, metrics, charts (bar + line), and tables
{
  const reportHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(EvaluationReportSection, {
        reports: [
          {
            evaluator: 'acme.evaluator.carbon@1.0.0',
            schema: 'ies.evaluation-report',
            schema_version: '1.0.0',
            title: 'Carbon Footprint Report',
            summary: 'Annual operational emissions summary',
            metrics: [{ id: 'co2', label: 'Annual CO2', value: 42.5, unit: 'tCO2' }],
            charts: [
              {
                id: 'monthly_co2',
                title: 'Monthly Emissions Bar',
                chart_type: 'bar',
                x_label: 'Month',
                y_label: 'Emissions',
                y_unit: 'tCO2',
                x_values: ['Jan', 'Feb'],
                series: [{ id: 'grid', label: 'Grid', values: [20, 22.5] }],
              },
              {
                id: 'cumulative_co2',
                title: 'Cumulative Line',
                chart_type: 'line',
                x_label: 'Month',
                y_label: 'Total',
                y_unit: 'tCO2',
                x_values: ['Jan', 'Feb'],
                series: [{ id: 'cum', label: 'Cumulative', values: [20, 42.5] }],
              },
              {
                id: 'area_co2',
                title: 'Intensity Area',
                chart_type: 'area',
                x_label: 'Month',
                y_label: 'Intensity',
                y_unit: 'tCO2/MWh',
                x_values: ['Jan', 'Feb'],
                series: [{ id: 'int', label: 'Intensity', values: [0.5, 0.45] }],
              },
              {
                id: 'scatter_co2',
                title: 'Cost vs CO2 Scatter',
                chart_type: 'scatter',
                x_label: 'Cost',
                y_label: 'Emissions',
                y_unit: 'tCO2',
                x_values: [10, 20],
                series: [{ id: 'pts', label: 'Cases', values: [25, 18] }],
              },
              {
                id: 'unsupported_radar',
                title: 'Unsupported Radar',
                chart_type: 'radar',
                x_label: 'Axis',
                y_label: 'Score',
                y_unit: '1',
                x_values: ['A', 'B'],
                series: [{ id: 'r', label: 'R', values: [1, 2] }],
              },
            ],
            tables: [
              {
                id: 'breakdown',
                title: 'Emission Breakdown',
                columns: [
                  { id: 'source', label: 'Source' },
                  { id: 'amount', label: 'Amount', unit: 'tCO2' },
                ],
                rows: [['Grid Electricity', 42.5]],
              },
            ],
          },
        ],
      }),
    ),
  )
  assert.ok(reportHtml.includes('Carbon Footprint Report'))
  assert.ok(reportHtml.includes('Annual operational emissions summary'))
  assert.ok(reportHtml.includes('42.5 tCO2'))
  assert.ok(reportHtml.includes('<svg'), 'bar, line, area, scatter charts must render SVG graphics')
  assert.ok(reportHtml.includes('<polygon'), 'area chart must render filled SVG polygon')
  assert.ok(reportHtml.includes('(10, 25)'), 'scatter chart must preserve numeric X/Y coordinates')
  assert.ok(reportHtml.includes('Monthly Emissions Bar'))
  assert.ok(reportHtml.includes('Cumulative Line'))
  assert.ok(reportHtml.includes('Intensity Area'))
  assert.ok(reportHtml.includes('Cost vs CO2 Scatter'))
  assert.ok(reportHtml.includes('Unsupported chart_type: radar'))
  assert.ok(reportHtml.includes('<table'), 'self-describing table must render HTML table')
  assert.ok(reportHtml.includes('Grid Electricity'))
  assert.ok(reportHtml.includes('var(--ies-viz-1)'), 'EvaluationReportSection must use unified --ies-viz-* palette')
  assert.ok(!reportHtml.includes('var(--ies-success)'), 'EvaluationReportSection must not use legacy status colors')
  assert.ok(!reportHtml.includes('var(--ies-warning)'), 'EvaluationReportSection must not use legacy status colors')
  assert.ok(!reportHtml.includes('var(--ies-danger)'), 'EvaluationReportSection must not use legacy status colors')
}

// 6b. Numeric x_values on line/area preserve true numeric spacing; string x_values remain discrete category axis
{
  const extractCircleCx = (html) => Array.from(html.matchAll(/<circle[^>]*cx="([0-9.]+)"/g)).map((m) => Number(m[1]))

  const numericHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(EvaluationReportSection, {
        reports: [
          {
            evaluator: 'acme.evaluator.sensitivity@1.0.0',
            schema: 'ies.evaluation-report',
            schema_version: '1.0.0',
            title: 'Sensitivity Report',
            metrics: [],
            charts: [
              {
                id: 'sens_line',
                title: 'Tariff Sensitivity',
                chart_type: 'line',
                x_label: 'Carbon Price',
                x_unit: 'CNY/t',
                y_label: 'NPV',
                y_unit: 'CNY',
                x_values: [0, 10, 100],
                series: [{ id: 'npv', label: 'NPV', values: [100, 90, 20] }],
              },
            ],
            tables: [],
          },
        ],
      }),
    ),
  )
  assert.ok(numericHtml.includes('data-x-axis-mode="numeric"'), 'numeric x_values must enable numeric X-axis')
  const numCx = extractCircleCx(numericHtml)
  assert.equal(numCx.length, 3)
  const numRatio = (numCx[1] - numCx[0]) / (numCx[2] - numCx[0])
  assert.ok(Math.abs(numRatio - 0.1) < 0.002, `expected x=10 at 10% of [0,100] span, got ${numRatio}`)
  assert.ok(numericHtml.includes('>20<') && numericHtml.includes('>80<'), 'numeric axis should render nice ticks')

  const categoryHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(EvaluationReportSection, {
        reports: [
          {
            evaluator: 'acme.evaluator.sensitivity@1.0.0',
            schema: 'ies.evaluation-report',
            schema_version: '1.0.0',
            title: 'Categorical Report',
            metrics: [],
            charts: [
              {
                id: 'cat_line',
                title: 'Scenario Labels',
                chart_type: 'line',
                x_label: 'Scenario',
                y_label: 'NPV',
                y_unit: 'CNY',
                x_values: ['0', '10', '100'],
                series: [{ id: 'npv', label: 'NPV', values: [100, 90, 20] }],
              },
            ],
            tables: [],
          },
        ],
      }),
    ),
  )
  assert.ok(categoryHtml.includes('data-x-axis-mode="category"'), 'string x_values must remain discrete category axis')
  const catCx = extractCircleCx(categoryHtml)
  assert.equal(catCx.length, 3)
  const catRatio = (catCx[1] - catCx[0]) / (catCx[2] - catCx[0])
  assert.ok(Math.abs(catRatio - 0.5) < 0.002, `expected string category midpoint 0.5, got ${catRatio}`)

  // 6c. Repeated / constant numeric X groups coincident samples into accessible distinct-X hover bands
  const extractHoverBands = (html) =>
    Array.from(html.matchAll(/<rect[^>]*class="ies-chart__hover-band"[^>]*aria-label="([^"]+)"/g)).map((m) => m[1])

  const constXHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(EvaluationReportSection, {
        reports: [
          {
            evaluator: 'acme.evaluator.sensitivity@1.0.0',
            schema: 'ies.evaluation-report',
            schema_version: '1.0.0',
            title: 'Constant X Report',
            metrics: [],
            charts: [
              {
                id: 'const_x',
                title: 'Constant X Samples',
                chart_type: 'line',
                x_label: 'Param',
                y_label: 'Value',
                y_unit: 'kW',
                x_values: [5, 5, 5],
                series: [{ id: 's', label: 'Power', values: [10, 20, 30] }],
              },
            ],
            tables: [],
          },
        ],
      }),
    ),
  )
  const constBands = extractHoverBands(constXHtml)
  assert.equal(constBands.length, 1, 'constant numeric X should collapse into one full-width band')
  assert.ok(
    constBands[0].includes('10 kW / 20 kW / 30 kW'),
    `constant X band must expose all coincident samples, got: ${constBands[0]}`,
  )

  const dupInteriorHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(EvaluationReportSection, {
        reports: [
          {
            evaluator: 'acme.evaluator.sensitivity@1.0.0',
            schema: 'ies.evaluation-report',
            schema_version: '1.0.0',
            title: 'Duplicate Interior X Report',
            metrics: [],
            charts: [
              {
                id: 'dup_x',
                title: 'Interior Duplicates',
                chart_type: 'line',
                x_label: 'Param',
                y_label: 'Value',
                y_unit: 'kW',
                x_values: [0, 1, 1, 1, 2],
                series: [{ id: 's', label: 'Power', values: [5, 10, 20, 30, 40] }],
              },
            ],
            tables: [],
          },
        ],
      }),
    ),
  )
  const dupBands = extractHoverBands(dupInteriorHtml)
  assert.equal(dupBands.length, 3, 'interior duplicate X must produce one band per distinct X')
  assert.ok(
    dupBands[1].includes('10 kW / 20 kW / 30 kW'),
    `interior duplicate X band must expose all 3 samples, got: ${dupBands[1]}`,
  )

  // 6d. Fractional numeric X range preserves distinguishable tick precision + numeric area & multi-series scatter viz fills
  const fracHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(EvaluationReportSection, {
        reports: [
          {
            evaluator: 'acme.evaluator.sensitivity@1.0.0',
            schema: 'ies.evaluation-report',
            schema_version: '1.0.0',
            title: 'Fractional & Area/Scatter Report',
            metrics: [],
            charts: [
              {
                id: 'frac_line',
                title: 'Small Fractional Range',
                chart_type: 'line',
                x_label: 'Rate',
                y_label: 'NPV',
                y_unit: 'CNY',
                x_values: [0.01, 0.015, 0.02],
                series: [{ id: 'npv', label: 'NPV', values: [100, 95, 90] }],
              },
              {
                id: 'const_frac',
                title: 'Single Constant Fractional X',
                chart_type: 'line',
                x_label: 'Rate',
                y_label: 'NPV',
                y_unit: 'CNY',
                x_values: [0.0125, 0.0125],
                series: [{ id: 'npv', label: 'NPV', values: [100, 105] }],
              },
              {
                id: 'narrow_large_k',
                title: 'Narrow Large Range (k)',
                chart_type: 'line',
                x_label: 'Capex',
                y_label: 'NPV',
                y_unit: 'CNY',
                x_values: [10000, 10050, 10100],
                series: [{ id: 'npv', label: 'NPV', values: [50, 45, 40] }],
              },
              {
                id: 'narrow_large_m',
                title: 'Narrow Large Range (M)',
                chart_type: 'line',
                x_label: 'Budget',
                y_label: 'NPV',
                y_unit: 'CNY',
                x_values: [1000000, 1000050, 1000100],
                series: [{ id: 'npv', label: 'NPV', values: [50, 45, 40] }],
              },
              {
                id: 'num_area',
                title: 'Numeric Area',
                chart_type: 'area',
                x_label: 'Carbon Price',
                y_label: 'Cost',
                y_unit: 'CNY',
                x_values: [0, 10, 100],
                series: [{ id: 'c', label: 'Cost', values: [10, 20, 50] }],
              },
              {
                id: 'multi_scatter',
                title: 'Multi-series Scatter',
                chart_type: 'scatter',
                x_label: 'X',
                y_label: 'Y',
                y_unit: '1',
                x_values: [1, 2],
                series: [
                  { id: 's1', label: 'Series 1', values: [10, 20] },
                  { id: 's2', label: 'Series 2', values: [15, 25] },
                ],
              },
            ],
            tables: [],
          },
        ],
      }),
    ),
  )
  for (const expectedTick of [
    '>0.01<',
    '>0.012<',
    '>0.014<',
    '>0.016<',
    '>0.018<',
    '>0.02<',
    '>0.0125<',
    '>10000<',
    '>10020<',
    '>10080<',
    '>10100<',
    '>1000000<',
    '>1000020<',
    '>1000100<',
  ]) {
    assert.ok(fracHtml.includes(expectedTick), `missing numeric X tick ${expectedTick}`)
  }
  const polyMatch = fracHtml.match(/<polygon[^>]*points="([^"]+)"/)
  assert.ok(polyMatch, 'numeric area chart must render polygon')
  const polyXs = polyMatch[1]
    .trim()
    .split(/\s+/)
    .map((pt) => Number(pt.split(',')[0]))
  // points format: firstX,base x0,y0 x1,y1 x2,y2 lastX,base -> indices 1,2,3 are x=0,10,100
  const areaRatio = (polyXs[2] - polyXs[1]) / (polyXs[3] - polyXs[1])
  assert.ok(Math.abs(areaRatio - 0.1) < 0.002, `expected numeric area x=10 at 10% span, got ${areaRatio}`)
  assert.ok(fracHtml.includes('fill:var(--ies-viz-1)'), 'scatter series 1 must use --ies-viz-1')
  assert.ok(fracHtml.includes('fill:var(--ies-viz-2)'), 'scatter series 2 must use --ies-viz-2')
}

// 7. Slice 1: financial perspective display & IRR label adapt to declared perspective
{
  for (const key of [
    'ies.result.fin_perspective',
    'ies.result.fin_perspective_project',
    'ies.result.fin_perspective_equity',
    'ies.result.irr_project',
    'ies.result.irr_equity',
    'ies.result.irr_generic',
  ]) {
    assert.ok(messagesZh[key], `missing zh key ${key}`)
    assert.ok(messagesEn[key], `missing en key ${key}`)
  }

  const tZh = (key) => messagesZh[key] ?? key
  assert.equal(financialIrrLabel('project', tZh), '项目投资 IRR')
  assert.equal(financialIrrLabel('equity', tZh), '资本金 IRR')
  assert.equal(financialIrrLabel('lender', tZh), 'lender IRR')
  assert.equal(financialIrrLabel(undefined, tZh), '内部收益率 IRR')
  assert.equal(
    formatFinancialPerspective('equity', 'Levered 70% debt', tZh),
    '资本金 (equity) — Levered 70% debt',
  )

  const baseEval = {
    rows: [],
    npv: '1000',
    npv_unit: 'CNY',
    irr: 0.12,
    irr_status: 'normal',
    static_payback: 5,
    static_status: 'recovered',
    dynamic_payback: 6,
    dynamic_status: 'recovered',
  }
  const equityHtml = renderToStaticMarkup(
    createElement(
      I18nProvider,
      null,
      createElement(SealedFinancialCore, {
        fin: {
          status: 'evaluated',
          perspective: 'equity',
          perspective_description: '股东资本金现金流视角',
          evaluation_years: 10,
          construction_period: 1,
          operation_years: 9,
          currency: 'CNY',
          price_basis: 'tax_inclusive',
          base_year: 2026,
          discount_rate: 0.08,
          construction_total: '10000',
          construction_total_unit: 'CNY',
          annual_fixed_om: '100',
          payments_applied: [],
          net_cashflows: [],
          construction_units: [],
          cost_items: [],
          amounts: [],
          cash_movements: [],
          assets: [],
          annual_operation: [],
          monthly_demand: [],
          tax_cash: {
            vat: [],
            vat_categories: [],
            refunds: [],
            income: [],
            depreciation: [],
            loss_balances: [],
            derived: [],
          },
          annual_net_flows: [],
          comparison: { mode: 'absolute' },
          evaluation: baseEval,
        },
      }),
    ),
  )
  assert.ok(equityHtml.includes('评价视角'))
  assert.ok(equityHtml.includes('资本金 (equity) — 股东资本金现金流视角'))
  assert.ok(equityHtml.includes('资本金 IRR'))
  assert.ok(!equityHtml.includes('项目投资 IRR'))
}

console.log('ALL F4 RESULTS/EVALUATOR CHECKS PASSED')
