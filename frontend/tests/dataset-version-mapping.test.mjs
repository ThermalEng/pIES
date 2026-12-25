/**
 * 数据集读取映射定向测试：按后端 _version_dict 权威形态消费，不补猜测值。
 *
 * 覆盖 `features/datasets` 经公开方法的读取映射：
 * 1. versions() 对真实形态版本保留全部业务值（id/版本/时域/分辨率/偏移/
 *    字段类型与单位与中文说明/units/质量率/许可/创建人）；
 * 2. 空 versions 列表合法为空，不抛错；
 * 3. 失败请求可见抛错，不回退空数据；
 * 4. list() 容忍 latest_version 缺席（无版本数据集的合法 null）；
 * 5. list() 的真空 {datasets: []} 合法为空；
 * 6. 缺 versions 具名键的畸形信封可见抛错，不回退空列表。
 * 另覆盖 integer/decimal 字段类型透传（features/datasets 纯映射）。
 * fetch 用桩代替（node22 原生 Response），业务值全为桩内真实形态内容。
 *
 * 运行（Docker，通过 esbuild 打包执行）：
 *   docker run --rm -v "$PWD/frontend:/workspace:ro" pies014b3-fe-build sh -c '
 *     /app/node_modules/.bin/esbuild /workspace/tests/dataset-version-mapping.test.mjs --bundle --platform=node \
 *       --format=esm --outfile=/tmp/dataset-version-mapping.mjs &&
 *     node /tmp/dataset-version-mapping.mjs'
 */

import {
  buildDatasetCsvFilename,
  downloadDatasetVersionCsv,
  formatSeriesDuration,
  listDatasets,
  listVersions,
} from '../src/features/datasets/index.ts'
import { messagesEn } from '../src/i18n/messages_en.ts'
import { messagesZh } from '../src/i18n/messages_zh.ts'
import { PAGE_MESSAGES_EN, PAGE_MESSAGES_ZH } from '../src/i18n/pageMessages.ts'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

// 与后端 api/datasets._version_dict 同形的真实形态版本（含 v1 质量报告）。
function fullVersion() {
  return {
    id: 11,
    dataset_id: 3,
    version_no: 2,
    resolution: '1h',
    fields: {
      e_load: { type: 'float', unit: 'kWh', description_zh: '电负荷', description_en: 'Electric load' },
      // 后端发布的 step 类型字面量即 integer：直接透传，不回退 float。
      step: { type: 'integer', unit: 'step', description_zh: '行序号', description_en: 'Row step index' },
      // 价格序列 price 列类型字面量即 decimal：直接透传，不归一化。
      price: { type: 'decimal', unit: 'CNY/kWh', description_zh: '能源价格', description_en: 'Energy price' },
    },
    units: { e_load: 'kWh', step: 'step', price: 'CNY/kWh' },
    quality_report: {
      tool: 'iesplan.dataset',
      generated_at: '2026-10-15T00:00:00+00:00',
      resolution: '1h',
      timeline: 'hourly',
      row_count: 8760,
      fixed_utc_offset_minutes: 480,
      checks: {
        row_count: { expected: 8760, actual: 8760, ok: true },
        timestamps: { ok: true, codes: [] },
        missing_values: { ok: false, total: 12, by_field: { e_load: 12 } },
        ranges: { ok: true, total: 0, by_field: {} },
        units: { ok: true },
      },
      diagnostics: [],
      has_blocking_errors: false,
    },
    provenance: { source_category: 'user_upload' },
    license: null,
    created_by: 5,
    created_at: '2026-10-15T00:00:00+00:00',
    created_reason: 'upload',
  }
}

function datasetRow(id, latestVersion) {
  return {
    dataset: {
      id,
      project_id: 7,
      name: `ds-${id}`,
      description: null,
      status: 'active',
      default_license: null,
      created_by: 5,
      created_at: '2026-10-15T00:00:00+00:00',
      updated_at: '2026-10-15T00:00:00+00:00',
    },
    latest_version: latestVersion,
  }
}

globalThis.fetch = async (url, init = {}) => {
  const text = String(url)
  const method = String(init.method ?? 'GET').toUpperCase()
  if (method === 'GET' && text.endsWith('/projects/7/datasets/3/versions/2/download')) {
    return new Response('step,e_load\n0,100\n', {
      status: 200,
      headers: { 'content-type': 'text/csv; charset=utf-8' },
    })
  }
  if (method === 'GET' && text.endsWith('/projects/7/datasets/3/versions/99/download')) {
    return new Response(JSON.stringify({ error: { code: 'RES-404-001' } }), { status: 404 })
  }
  if (method === 'GET' && text.endsWith('/projects/7/datasets')) {
    return new Response(
      JSON.stringify({ datasets: [datasetRow(3, null), datasetRow(4, fullVersion())] }),
      { status: 200 },
    )
  }
  if (method === 'GET' && text.includes('/projects/7/datasets/3')) {
    return new Response(
      JSON.stringify({ dataset: datasetRow(3, null).dataset, versions: [fullVersion()] }),
      { status: 200 },
    )
  }
  if (method === 'GET' && text.includes('/projects/7/datasets/9')) {
    return new Response(
      JSON.stringify({ dataset: datasetRow(9, null).dataset, versions: [] }),
      { status: 200 },
    )
  }
  if (method === 'GET' && text.includes('/projects/7/datasets/5')) {
    return new Response(JSON.stringify({ error: { code: 'API-500-001' } }), { status: 500 })
  }
  if (method === 'GET' && text.includes('/projects/7/datasets/6')) {
    // 畸形体：缺 versions 具名键，不得静默为空列表。
    return new Response(JSON.stringify({ dataset: datasetRow(6, null).dataset }), { status: 200 })
  }
  if (method === 'GET' && text.endsWith('/projects/8/datasets')) {
    return new Response(JSON.stringify({ datasets: [] }), { status: 200 })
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

// 1. 真实形态版本：全部业务值保留，无猜测填充。
{
  const versions = await listVersions(7, 3)
  check('版本数', versions.length === 1, `n=${versions.length}`)
  const v = versions[0]
  check('身份三元组', v.id === 11 && v.dataset_id === 3 && v.version_no === 2)
  check('分辨率', v.resolution === '1h')
  check('不含已删 timeline/fixed_utc_offset_minutes', !('timeline' in v) && !('fixed_utc_offset_minutes' in v))
  check('字段类型透传', v.fields.e_load.type === 'float' && v.fields.step.type === 'integer')
  check('decimal 类型保留', v.fields.price.type === 'decimal' && v.units.price === 'CNY/kWh')
  check('字段单位说明', v.fields.e_load.unit === 'kWh' && v.fields.e_load.description === '电负荷')
  check('单位表', v.units.e_load === 'kWh' && v.units.step === 'step')
  check('缺失率实算', v.quality_report?.missing_rate === 12 / 8760, `r=${v.quality_report?.missing_rate}`)
  check('越界率实算', v.quality_report?.outlier_rate === 0)
  check('行数透传', v.quality_report?.row_count === 8760, `rows=${v.quality_report?.row_count}`)
  check('许可缺席保留 null', v.license === null)
  check('创建人/事由', v.created_by === 5 && v.created_reason === 'upload')
}

// 2. 空版本列表合法为空。
{
  const versions = await listVersions(7, 9)
  check('空版本列表', Array.isArray(versions) && versions.length === 0)
}

// 3. 失败请求可见抛错，不回退空数据。
{
  const err = await expectApiError(listVersions(7, 5))
  check('失败抛错', err !== null)
  check('服务端状态保留', err?.status === 500, `status=${err?.status}`)
}

// 4. 列表容忍 latest_version 缺席；空列表合法。
{
  const page = await listDatasets({ project_id: 7 })
  check('列表行数', page.items.length === 2, `n=${page.items.length}`)
  check('行身份', page.items[0].id === 3 && page.items[1].id === 4)
  // 首行 latest_version 为 null（无版本数据集）仍是合法行，不阻断列表。
}

// 5. 真空数据集列表：{datasets: []} 合法为空。
{
  const page = await listDatasets({ project_id: 8 })
  check('空数据集列表', Array.isArray(page.items) && page.items.length === 0)
}

// 6. 畸形信封（缺 versions 具名键）必须可见抛错，不得回退空列表。
{
  const err = await expectApiError(listVersions(7, 6))
  check('畸形抛错', err !== null)
}

// 7. formatSeriesDuration：分辨率、闰年、项目基线全运营期、非整年回退与非法输入边界。
{
  const baseline25y = { resolution: '1h', start_year: 2026, operation_years: 25 } // 9131d (6 leap years)
  const baseline2yLeap = { resolution: '1h', start_year: 2024, operation_years: 2 } // 731d (2024 leap + 2025)
  const baseline1yLeap = { resolution: '1h', start_year: 2024, operation_years: 1 } // 366d

  const cases = [
    // Sub-hour & hour across 15min / 30min / 1h
    ['15min 1步', { rowCount: 1, resolution: '15min', locale: 'zh' }, '15min'],
    ['15min 3步', { rowCount: 3, resolution: '15min', locale: 'en' }, '45min'],
    ['15min 4步=1h', { rowCount: 4, resolution: '15min', locale: 'zh' }, '1h'],
    ['15min 5步=75min', { rowCount: 5, resolution: '15min', locale: 'en' }, '75min'],
    ['15min 96步=24h', { rowCount: 96, resolution: '15min', locale: 'zh' }, '24h'],
    ['15min 192步=48h', { rowCount: 192, resolution: '15min', locale: 'en' }, '48h'],
    ['15min 288步=3天', { rowCount: 288, resolution: '15min', locale: 'zh' }, '3 天'],
    ['15min 288步=3d', { rowCount: 288, resolution: '15min', locale: 'en' }, '3d'],
    ['30min 1步', { rowCount: 1, resolution: '30min', locale: 'zh' }, '30min'],
    ['30min 2步=1h', { rowCount: 2, resolution: '30min', locale: 'en' }, '1h'],
    ['30min 3步=90min', { rowCount: 3, resolution: '30min', locale: 'zh' }, '90min'],
    ['30min 48步=24h', { rowCount: 48, resolution: '30min', locale: 'en' }, '24h'],
    ['1h 1步', { rowCount: 1, resolution: '1h', locale: 'zh' }, '1h'],
    ['1h 24步', { rowCount: 24, resolution: '1h', locale: 'en' }, '24h'],
    ['1h 48步', { rowCount: 48, resolution: '1h', locale: 'zh' }, '48h'],
    ['1h 50步非整日保持小时', { rowCount: 50, resolution: '1h', locale: 'zh' }, '50h'],
    ['1h 72步=3天', { rowCount: 72, resolution: '1h', locale: 'zh' }, '3 天'],
    ['1h 168步=7d', { rowCount: 168, resolution: '1h', locale: 'en' }, '7d'],
    // 365d & 366d (non-leap & leap single year)
    ['1h 365天', { rowCount: 8760, resolution: '1h', locale: 'zh' }, '365 天'],
    ['1h 365d', { rowCount: 8760, resolution: '1h', locale: 'en' }, '365d'],
    ['1h 366天闰年', { rowCount: 8784, resolution: '1h', locale: 'zh' }, '366 天'],
    ['1h 366d闰年', { rowCount: 8784, resolution: '1h', locale: 'en' }, '366d'],
    ['30min 365d', { rowCount: 17520, resolution: '30min', locale: 'en' }, '365d'],
    ['30min 366天', { rowCount: 17568, resolution: '30min', locale: 'zh' }, '366 天'],
    ['15min 365天', { rowCount: 35040, resolution: '15min', locale: 'zh' }, '365 天'],
    ['15min 366d', { rowCount: 35136, resolution: '15min', locale: 'en' }, '366d'],
    ['1年期基线仍按天数展示366d', { rowCount: 8784, resolution: '1h', locale: 'en', projectBaseline: baseline1yLeap }, '366d'],
    // Multi-year exact project baseline horizon (with leap years)
    ['25年基线 1h zh', { rowCount: 219144, resolution: '1h', locale: 'zh', projectBaseline: baseline25y }, '25 年'],
    ['25年基线 1h en', { rowCount: 219144, resolution: '1h', locale: 'en', projectBaseline: baseline25y }, '25y'],
    ['25年基线 30min en', { rowCount: 438288, resolution: '30min', locale: 'en', projectBaseline: baseline25y }, '25y'],
    ['25年基线 15min zh', { rowCount: 876576, resolution: '15min', locale: 'zh', projectBaseline: baseline25y }, '25 年'],
    ['2年含闰年基线 1h zh', { rowCount: 17544, resolution: '1h', locale: 'zh', projectBaseline: baseline2yLeap }, '2 年'],
    ['2年含闰年基线 1h en', { rowCount: 17544, resolution: '1h', locale: 'en', projectBaseline: baseline2yLeap }, '2y'],
    // Multi-year fallback without projectBaseline & non-year day counts
    ['无基线 2年平年 730d', { rowCount: 17520, resolution: '1h', locale: 'en' }, '2y'],
    ['无基线 2年含闰年 731d', { rowCount: 17544, resolution: '1h', locale: 'zh' }, '2 年'],
    ['无基线 25年 9131d', { rowCount: 219144, resolution: '1h', locale: 'en' }, '25y'],
    ['非整年 400天', { rowCount: 9600, resolution: '1h', locale: 'zh' }, '400 天'],
    ['非整年 550d', { rowCount: 13200, resolution: '1h', locale: 'en' }, '550d'],
    ['非整年 1000天', { rowCount: 24000, resolution: '1h', locale: 'zh' }, '1000 天'],
    // Invalid / unknown inputs -> null
    ['未知分辨率 5min', { rowCount: 8760, resolution: '5min', locale: 'zh' }, null],
    ['未知分辨率 1d', { rowCount: 365, resolution: '1d', locale: 'en' }, null],
    ['空分辨率', { rowCount: 8760, resolution: '', locale: 'zh' }, null],
    ['null 分辨率', { rowCount: 8760, resolution: null, locale: 'en' }, null],
    ['零步数', { rowCount: 0, resolution: '1h', locale: 'zh' }, null],
    ['负步数', { rowCount: -24, resolution: '1h', locale: 'en' }, null],
    ['非整数步数', { rowCount: 12.5, resolution: '1h', locale: 'zh' }, null],
    ['NaN 步数', { rowCount: Number.NaN, resolution: '1h', locale: 'en' }, null],
    ['null 步数', { rowCount: null, resolution: '1h', locale: 'zh' }, null],
    ['undefined 步数', { rowCount: undefined, resolution: '1h', locale: 'en' }, null],
  ]

  for (const [label, opts, expected] of cases) {
    const actual = formatSeriesDuration(opts)
    check(`formatSeriesDuration: ${label}`, actual === expected, `got=${String(actual)} expected=${String(expected)}`)
  }
}

// 8. 新增数据时间长度与 CSV 下载 i18n 键中英文对称，且已清理死键不残留。
{
  const newKeys = [
    ['ies.data.duration', []],
    ['ies.data.steps_count', ['{count}']],
    ['ies.data.full_horizon_pending', ['{years}']],
    ['ies.data.download_csv', []],
  ]
  for (const [key, placeholders] of newKeys) {
    const zhVal = PAGE_MESSAGES_ZH[key]
    const enVal = PAGE_MESSAGES_EN[key]
    check(`i18n 键对称: ${key}`, typeof zhVal === 'string' && zhVal.length > 0 && typeof enVal === 'string' && enVal.length > 0)
    for (const ph of placeholders) {
      check(`i18n 占位符对称: ${key} ${ph}`, zhVal?.includes(ph) && enVal?.includes(ph))
    }
  }
  for (const removedPageKey of ['ies.data.version_detail', 'ies.data.provenance_detail', 'ies.data.latest']) {
    check(
      `已删 pageMessages 键不残留: ${removedPageKey}`,
      !(removedPageKey in PAGE_MESSAGES_ZH) && !(removedPageKey in PAGE_MESSAGES_EN),
    )
  }
  for (const removedMsgKey of ['ies.data.versions', 'ies.data.fields', 'ies.data.field_unit']) {
    check(
      `已删 messages 键不残留: ${removedMsgKey}`,
      !(removedMsgKey in messagesZh) && !(removedMsgKey in messagesEn),
    )
  }
}

// 9. downloadDatasetVersionCsv：成功返回原始 CSV Blob，失败显式抛 ApiError。
{
  const blob = await downloadDatasetVersionCsv(7, 3, 2)
  check('CSV 下载返回 Blob', blob instanceof Blob)
  check('CSV 下载正文一致', (await blob.text()) === 'step,e_load\n0,100\n')
  const err = await expectApiError(downloadDatasetVersionCsv(7, 3, 99))
  check('CSV 下载 404 抛错', err !== null && err.status === 404, `status=${err?.status}`)
}

// 10. buildDatasetCsvFilename：与后端 lifecycle._safe_csv_filename 行为完全一致。
{
  const filenameCases = [
    ['常规 ASCII 名称', ['electric_load', 12, 1], 'electric_load_v1.csv'],
    ['保留合法连续下划线（D2 回归）', ['d2_a1____gonmz8', 12, 1], 'd2_a1____gonmz8_v1.csv'],
    ['保留 UTF-8 中文名称', ['园区电负荷-2026', 12, 3], '园区电负荷-2026_v3.csv'],
    ['连续非法路径字符折叠为单个下划线', ['a<>:"/\\|?*;b', 12, 2], 'a_b_v2.csv'],
    ['已有下划线紧邻非法字符各自保留', ['a_?b', 12, 1], 'a__b_v1.csv'],
    ['控制字符（0x00-0x1f 与 0x7f）折叠为单个下划线', ['load\x00\t\r\n\x1f\x7fdata', 12, 1], 'load_data_v1.csv'],
    ['首尾清理空格点与下划线且不清理全角空格', [' ..__name..__ ', 12, 4], 'name_v4.csv'],
    ['首尾全角空格按 Python strip(" ._") 保留', ['\u3000电负荷\u3000', 12, 1], '\u3000电负荷\u3000_v1.csv'],
    ['首尾非法字符转下划线后被 strip', ['///load***', 12, 1], 'load_v1.csv'],
    ['超 80 字符截断并清理截断后尾部点与空格下划线', [`${'a'.repeat(77)}. _extra`, 12, 5], `${'a'.repeat(77)}_v5.csv`],
    ['按 Unicode code point（含代理对 emoji）截断至 80', [`${'⚡'.repeat(40)}${'🔥'.repeat(45)}`, 12, 1], `${'⚡'.repeat(40)}${'🔥'.repeat(40)}_v1.csv`],
    ['空字符串回退 dataset_<id>', ['', 42, 1], 'dataset_42_v1.csv'],
    ['全非法/点空格下划线回退 dataset_<id>', [' ._/\\:*?"<>|;\x00\x7f ', 99, 7], 'dataset_99_v7.csv'],
  ]

  for (const [label, [name, id, ver], expected] of filenameCases) {
    const actual = buildDatasetCsvFilename(name, id, ver)
    check(`buildDatasetCsvFilename: ${label}`, actual === expected, `got=${JSON.stringify(actual)} expected=${JSON.stringify(expected)}`)
  }
}

if (failures > 0) {
  console.log(`${failures} 项失败`)
  process.exitCode = 1
} else {
  console.log('全部通过')
}
