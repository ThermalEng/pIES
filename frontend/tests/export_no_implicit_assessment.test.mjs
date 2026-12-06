/**
 * Excel 与项目包导出定向单测（固定引用不可变证据包，无内置四维评估前置调用）。
 *
 * 验证：
 * 1. exports.excel 直接 POST /projects/{id}/exports/excel，携带精确 {evidence_package_id, lang}，
 *    零 /result/assessments 或 /result/assess 请求；
 * 2. 服务端 500 错误原样透传；
 * 3. 项目包按对象 ID 下载，零 assess 请求。
 */

import { exportTaskReport } from '../src/application/exportTaskReport'
import { exportPackage } from '../src/features/exports'

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

function installStub({ excelStatus = 200 } = {}) {
  const calls = []
  const bodies = []
  globalThis.fetch = async (url, init = {}) => {
    const text = String(url)
    const method = String(init.method ?? 'GET').toUpperCase()
    const entry = `${method} ${text}`
    if (method === 'POST' && /\/projects\/\d+\/exports\/excel$/.test(text)) {
      calls.push(entry)
      bodies.push(init.body ? JSON.parse(String(init.body)) : null)
      if (excelStatus !== 200) {
        return new Response('{"detail":"boom"}', { status: excelStatus })
      }
      return new Response(JSON.stringify({ object_id: 23, file_name: 'report.xlsx' }), { status: 200 })
    }
    if (method === 'POST' && /\/projects\/\d+\/exports\/package$/.test(text)) {
      calls.push(entry)
      return new Response(JSON.stringify({ object_id: 31, file_name: 'project-package.zip' }), { status: 200 })
    }
    if (method === 'GET' && text.includes('/exports/package/31/download')) {
      calls.push(entry)
      return new Response(new Uint8Array([80, 75, 3, 4]), { status: 200 })
    }
    if (method === 'GET' && text.includes('/exports/excel/23/download')) {
      calls.push(entry)
      return new Response(new Uint8Array([1, 2, 3]), { status: 200 })
    }
    calls.push(`${entry} [UNMATCHED-STUB-500]`)
    return new Response('{"error":"unexpected"}', { status: 500 })
  }
  return { calls, bodies }
}

function excelInput(taskId, packageId, lang = 'zh') {
  return { project_id: 5, task_id: taskId, evidence_package_id: packageId, include_hourly: true, lang }
}

// 1. 直接引用证据包导出 Excel，无任何评估请求
for (const [taskId, pkgId, lang] of [[7, 26, 'zh'], [8, 27, 'en']]) {
  const { calls, bodies } = installStub()
  const exported = await exportTaskReport(excelInput(taskId, pkgId, lang))
  check(`任务${taskId}正常导出文件`, exported.filename === 'report.xlsx' && exported.blob instanceof Blob, exported.filename)
  check(
    `任务${taskId}请求体仅含证据包与语言`,
    bodies.length === 1 &&
      bodies[0].evidence_package_id === pkgId &&
      bodies[0].lang === lang &&
      !('assessment_id' in bodies[0]),
    JSON.stringify(bodies),
  )
  check(
    `任务${taskId}零assess请求`,
    !calls.some((c) => c.includes('/result/assess')),
    calls.join(';'),
  )
}

// 2. 导出失败 500 原错透传
{
  const { calls } = installStub({ excelStatus: 500 })
  try {
    await exportTaskReport(excelInput(9, 28))
    check('导出失败直接抛错', false, '未抛错')
  } catch (err) {
    check('导出失败透传500状态', err?.status === 500, `status=${err?.status}`)
    check('导出失败不触发下载', !calls.some((c) => c.includes('/download')), calls.join(';'))
  }
}

// 3. 项目包按对象 ID 下载
{
  const { calls } = installStub()
  const got = await exportPackage({ project_id: 5, include_versions: true })
  const bytes = new Uint8Array(await got.blob.arrayBuffer())
  check(
    '按对象 ID 下载包文件',
    got.filename === 'project-package.zip' && bytes.length === 4 && bytes[0] === 80,
    `${got.filename}/${bytes.length}`,
  )
  check('包导出零assess请求', !calls.some((c) => c.includes('/result/assess')), calls.join(';'))
}

if (failures > 0) {
  console.error(`${failures} check(s) FAILED`)
  process.exitCode = 1
} else {
  console.log('all direct evidence export checks passed')
}
