/**
 * R5/R6 逐时适配消费回归：17 条序列全量可达。
 *
 * 覆盖 `features/results` readHourly 对已封存 `hourly_refs.series`
 * 的直接类型化消费：声明列表有多少取多少（无静默截断），每条的值、
 * 身份、单位与桩给定的真实内容一致；第 17 条必须真实返回。
 * 成功返回 `{absent:false, flows, series}`（缺席/失败语义见 hourly_absence）。
 * fetch 用桩代替（node22 原生 Response/fetch），业务值全为桩内真实数组，
 * 不 mock 成功语义本身之外的任何行为。
 *
 * 运行（仓库根目录；只在 Docker 构建和执行，复用前端已有 esbuild）：
 *   docker build --target build -f frontend/Dockerfile -t pies-focused-tests .
 *   docker run --rm pies-focused-tests sh -ec './node_modules/.bin/esbuild tests/hourly_consume.test.mjs --bundle --platform=node --format=esm --outfile=/tmp/focused.mjs; node /tmp/focused.mjs'
 * 验证后删除自建 pies-focused-tests 镜像，不删除基础镜像。
 */

import { readHourly } from '../src/features/results'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

// 17 条公开序列：身份/单位各异，值各异（含正/零/负）。
const SERIES = Array.from({ length: 17 }, (_, i) => ({
  kind: 'device',
  series_id: `inst${i}.var${i}`,
  instance_id: `inst${i}`,
  variable_id: `var${i}`,
  unit: i % 3 === 0 ? 'kW' : i % 3 === 1 ? 'kWh' : '1',
  values: Array.from({ length: 10 }, (_, t) => (i - 8) * 100 + t * (i % 2 === 0 ? 1 : -1)),
}))
const { values: systemValues, unit: systemUnit } = SERIES[16]
SERIES[16] = {
  kind: 'system', series_id: 'system:inst0.var0', block: 'inst0', variable: 'var0',
  unit: systemUnit, values: systemValues,
}
const ROWS = 10
const requestedFields = []
let hourlyRequestCount = 0
let resultRequestCount = 0

const byId = new Map(SERIES.map((s) => [s.series_id, s]))

globalThis.fetch = async (url) => {
  const text = String(url)
  if (text.includes('/result/hourly')) {
    hourlyRequestCount += 1
    const query = new URL(text, 'http://x').searchParams
    const fields = query.getAll('fields')
    const start = Number(query.get('start') ?? 0)
    const end = Math.min(Number(query.get('end') ?? ROWS), ROWS)
    const limit = Math.max(1, Number(query.get('limit') ?? ROWS))
    const chunkEnd = Math.min(end, start + limit)
    const series = {}
    for (const field of fields) {
      requestedFields.push(field)
      const full = byId.get(field).values
      const { values, series_id, ...identity } = byId.get(field)
      series[field] = {
        field,
        ...identity,
        values: full.slice(start, chunkEnd),
      }
    }
    const body = {
      start,
      end: chunkEnd,
      next_start: chunkEnd < end ? chunkEnd : null,
      total_rows: ROWS,
      series,
    }
    return new Response(JSON.stringify(body), { status: 200 })
  }
  if (text.endsWith('/result')) {
    resultRequestCount += 1
    return new Response(
      JSON.stringify({
        result: {
          hourly_refs: [{
            object_id: 7,
            fields: SERIES.map((s) => s.series_id),
            rows: ROWS,
            series: SERIES.map(({ values, ...identity }) => identity),
          }],
        },
      }),
      { status: 200 },
    )
  }
  return new Response('{"error": "unexpected "}', { status: 500 })
}

const out = await readHourly(7, 9)
check('全量17条单次批量请求完成', hourlyRequestCount === 1, String(hourlyRequestCount))
const prefetched = [{
  rows: ROWS,
  series: SERIES.map(({ values, ...identity }) => identity),
}]
const resultCallsBefore = resultRequestCount
const window = await readHourly(7, 9, { start: 5, limit: 3 }, undefined, prefetched)
check('复用prefetchedRefs不重复拉取/result', resultRequestCount === resultCallsBefore, `${resultCallsBefore}->${resultRequestCount}`)
check('窗口单次批量请求完成', hourlyRequestCount === 2, String(hourlyRequestCount))
check('窗口保留真实全周期行号', window.start === 5 && window.end === 8 && window.totalRows === ROWS)
check('窗口不删除序列', window.series.length === SERIES.length)
check('窗口只返回请求范围的原始数值', SERIES.every(s =>
  JSON.stringify(window.flows[s.series_id]) === JSON.stringify(s.values.slice(5, 8))))

check('成功非缺席', out.absent === false, JSON.stringify(out.absent))
check('17 条全部返回', Object.keys(out.flows).length === 17, String(Object.keys(out.flows).length))
check('请求覆盖全部声明', new Set(requestedFields).size === 17, JSON.stringify(requestedFields))
const last = SERIES[16]
check(
  '第17条真实值不丢',
  JSON.stringify(out.flows[last.series_id]) === JSON.stringify(last.values),
)
let identitiesOk = true
for (const s of SERIES) {
  const meta = out.series.find((m) => m.series_id === s.series_id)
  if (!meta || meta.kind !== s.kind || meta.unit !== s.unit ||
      (s.kind === 'device' ? meta.instance_id !== s.instance_id || meta.variable_id !== s.variable_id
        : meta.block !== s.block || meta.variable !== s.variable || 'instance_id' in meta)) {
    identitiesOk = false
    break
  }
  if (JSON.stringify(out.flows[s.series_id]) !== JSON.stringify(s.values)) {
    identitiesOk = false
    break
  }
}
check('17 条值与身份单位一致', identitiesOk)

if (failures > 0) {
  console.error(`${failures} check(s) FAILED`)
  process.exitCode = 1
} else {
  console.log('all hourly consume checks passed')
}
