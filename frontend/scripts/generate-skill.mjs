#!/usr/bin/env node
/**
 * 官方 MCP 协同方法论 Skill 包确定性打包器（1.5.0-S3）。
 *
 * 将仓库唯一源 `skills/pies-mcp-workflow/` 确定性打包为静态分发 ZIP：
 *   `frontend/public/skills/pies-mcp-workflow.zip`
 *
 * 零外部二进制或第三方 npm 依赖（仅使用 Node 内置 fs/path/zlib）：
 * - 固定条目排序与固定 DOS 时间戳（2020-01-01 00:00:00）确保可复现构建；
 * - 生成物由 vite 拷贝进 dist/skills/ 供 SettingsPage 与帮助中心直接下载；
 * - 环境变量 SKILLS_DIR 可覆盖源目录位置（Docker 构建上下文传入 /skills）。
 */

import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { deflateRawSync } from 'node:zlib'

const SKILLS_DIR = resolve(process.env.SKILLS_DIR || join(process.cwd(), '..', 'skills'))
const SKILL_NAME = 'pies-mcp-workflow'
const SOURCE_DIR = join(SKILLS_DIR, SKILL_NAME)
const OUT_FILE = join(process.cwd(), 'public', 'skills', `${SKILL_NAME}.zip`)

// 固定 DOS 时间戳: 2020-01-01 00:00:00
const FIXED_DOS_TIME = 0
const FIXED_DOS_DATE = ((2020 - 1980) << 9) | (1 << 5) | 1

const CRC_TABLE = (() => {
  const table = new Uint32Array(256)
  for (let i = 0; i < 256; i++) {
    let c = i
    for (let k = 0; k < 8; k++) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    }
    table[i] = c >>> 0
  }
  return table
})()

function crc32(buf) {
  let crc = 0xffffffff
  for (let i = 0; i < buf.length; i++) {
    crc = CRC_TABLE[(crc ^ buf[i]) & 0xff] ^ (crc >>> 8)
  }
  return (crc ^ 0xffffffff) >>> 0
}

function collectFiles(rootDir) {
  const results = []
  const walk = (dir) => {
    for (const entry of readdirSync(dir).sort()) {
      if (entry.startsWith('.')) continue
      const abs = join(dir, entry)
      const st = statSync(abs)
      if (st.isDirectory()) {
        walk(abs)
      } else if (st.isFile()) {
        const rel = relative(rootDir, abs).split('\\').join('/')
        results.push({ name: `${SKILL_NAME}/${rel}`, data: readFileSync(abs) })
      }
    }
  }
  walk(rootDir)
  results.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
  return results
}

function buildDeterministicZip(entries) {
  const localParts = []
  const centralParts = []
  let offset = 0

  for (const { name, data } of entries) {
    const nameBuf = Buffer.from(name, 'utf8')
    const compressed = deflateRawSync(data, { level: 9 })
    const crc = crc32(data)

    const localHeader = Buffer.alloc(30)
    localHeader.writeUInt32LE(0x04034b50, 0) // Local file header signature
    localHeader.writeUInt16LE(20, 4) // Version needed to extract (2.0)
    localHeader.writeUInt16LE(0x0800, 6) // UTF-8 filename flag
    localHeader.writeUInt16LE(8, 8) // Compression method: deflate
    localHeader.writeUInt16LE(FIXED_DOS_TIME, 10)
    localHeader.writeUInt16LE(FIXED_DOS_DATE, 12)
    localHeader.writeUInt32LE(crc, 14)
    localHeader.writeUInt32LE(compressed.length, 18)
    localHeader.writeUInt32LE(data.length, 22)
    localHeader.writeUInt16LE(nameBuf.length, 26)
    localHeader.writeUInt16LE(0, 28) // Extra field length

    localParts.push(localHeader, nameBuf, compressed)

    const centralHeader = Buffer.alloc(46)
    centralHeader.writeUInt32LE(0x02014b50, 0) // Central file header signature
    centralHeader.writeUInt16LE((3 << 8) | 20, 4) // Version made by: Unix, 2.0
    centralHeader.writeUInt16LE(20, 6) // Version needed
    centralHeader.writeUInt16LE(0x0800, 8) // UTF-8 filename flag
    centralHeader.writeUInt16LE(8, 10) // Compression method: deflate
    centralHeader.writeUInt16LE(FIXED_DOS_TIME, 12)
    centralHeader.writeUInt16LE(FIXED_DOS_DATE, 14)
    centralHeader.writeUInt32LE(crc, 16)
    centralHeader.writeUInt32LE(compressed.length, 20)
    centralHeader.writeUInt32LE(data.length, 24)
    centralHeader.writeUInt16LE(nameBuf.length, 28)
    centralHeader.writeUInt16LE(0, 30) // Extra length
    centralHeader.writeUInt16LE(0, 32) // Comment length
    centralHeader.writeUInt16LE(0, 34) // Disk number start
    centralHeader.writeUInt16LE(0, 36) // Internal attributes
    centralHeader.writeUInt32LE((0o100644 << 16) >>> 0, 38) // External attributes
    centralHeader.writeUInt32LE(offset, 42) // Relative offset of local header

    centralParts.push(centralHeader, nameBuf)
    offset += localHeader.length + nameBuf.length + compressed.length
  }

  const centralSize = centralParts.reduce((sum, part) => sum + part.length, 0)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054b50, 0) // End of central directory signature
  eocd.writeUInt16LE(0, 4) // Disk number
  eocd.writeUInt16LE(0, 6) // Central dir start disk
  eocd.writeUInt16LE(entries.length, 8)
  eocd.writeUInt16LE(entries.length, 10)
  eocd.writeUInt32LE(centralSize, 12)
  eocd.writeUInt32LE(offset, 16)
  eocd.writeUInt16LE(0, 20) // Comment length

  return Buffer.concat([...localParts, ...centralParts, eocd])
}

function main() {
  const entries = collectFiles(SOURCE_DIR)
  if (!entries.some((e) => e.name === `${SKILL_NAME}/SKILL.md`)) {
    throw new Error(`官方 Skill 源目录缺少 ${SKILL_NAME}/SKILL.md: ${SOURCE_DIR}`)
  }
  const zipBuf = buildDeterministicZip(entries)
  mkdirSync(dirname(OUT_FILE), { recursive: true })
  writeFileSync(OUT_FILE, zipBuf)
  console.log(
    `[skill] 官方 Skill 包生成: ${OUT_FILE} (${entries.length} 个文件, ${zipBuf.length} 字节)`,
  )
}

main()
