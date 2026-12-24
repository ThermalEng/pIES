/**
 * 上传文件头判定纯逻辑回归(uploadHeadScan.ts)。
 *
 * 运行(在 frontend 目录, Docker 内):
 *   npx esbuild src/pages/uploadHeadScan.ts --bundle --format=cjs \
 *     --outfile=/tmp/upload-head-scan.cjs
 *   node tests/upload_head_scan.test.mjs
 */

import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const mod = require('/tmp/upload-head-scan.cjs')

const { decideHeadMode } = mod

let failures = 0
function check(name, cond) {
  if (cond) {
    console.log(`ok - ${name}`)
  } else {
    failures += 1
    console.error(`FAIL - ${name}`)
  }
}

const STEP_HEAD = [
  '# schema: ies.device-data',
  '# schema_version: 1.0.0',
  '# resolution: 1h',
  'step,electricity_demand',
  '0,48',
].join('\n')
const LEGACY_PRICE_HEAD = [
  '# schema: ies.price-series',
  '# schema_version: 1.0.0',
  '# resolution: 1h',
  '# unit: CNY/kWh',
  'step,price',
  '0,0.7',
].join('\n')
const GENERIC_HEAD = 'timestamp,e_load\n2025-01-01 00:00,100\n'

check('step 头判为 device-data', JSON.stringify(decideHeadMode(STEP_HEAD)) === JSON.stringify({ mode: 'device-data', resolution: '1h' }))
check('通用头判为 generic', JSON.stringify(decideHeadMode(GENERIC_HEAD)) === JSON.stringify({ mode: 'generic', resolution: null }))
check('已退役 ies.price-series 头判为 generic', JSON.stringify(decideHeadMode(LEGACY_PRICE_HEAD)) === JSON.stringify({ mode: 'generic', resolution: null }))
check('价格无 resolution 不判 step', decideHeadMode('# schema: ies.price-series\nstep,price\n').mode === 'generic')
check('有 schema 无 resolution 不判 step', decideHeadMode('# schema: ies.device-data\nstep,x\n').mode === 'generic')
check('空头判为 generic', decideHeadMode('').mode === 'generic')
check('首行非注释即停', decideHeadMode('timestamp,e_load\n# schema: ies.device-data\n').mode === 'generic')

if (failures > 0) {
  console.error(`${failures} 个断言失败`)
  process.exit(1)
}
console.log('全部通过')
