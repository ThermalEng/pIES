import assert from 'node:assert/strict'
import { detectBrowserLocale, getLocale, initializeLocale, resolveLocale, translateError } from '../src/i18n/index.ts'
import { PAGE_MESSAGES_EN, PAGE_MESSAGES_ZH } from '../src/i18n/pageMessages.ts'
import { ApiError } from '../src/types.ts'

// Browser language detection (first visit, no stored preference)
assert.equal(detectBrowserLocale(['zh-CN', 'en-US']), 'zh')
assert.equal(detectBrowserLocale(['zh-TW']), 'zh')
assert.equal(detectBrowserLocale(['zh-Hans-CN']), 'zh')
assert.equal(detectBrowserLocale(['en-US', 'zh-CN']), 'en')
assert.equal(detectBrowserLocale(['en-GB']), 'en')
assert.equal(detectBrowserLocale(['de-DE', 'zh-CN']), 'zh')
assert.equal(detectBrowserLocale(['fr-FR', 'en-US']), 'en')
assert.equal(detectBrowserLocale(['ja-JP']), 'en')
assert.equal(detectBrowserLocale([], 'zh-CN'), 'zh')
assert.equal(detectBrowserLocale([], 'en-US'), 'en')
assert.equal(detectBrowserLocale([], 'de-DE'), 'en')
assert.equal(detectBrowserLocale([], ''), 'zh')
assert.equal(detectBrowserLocale(undefined, undefined), 'zh')

// Stored preference always overrides browser language
assert.equal(resolveLocale('zh', ['en-US'], 'en-US'), 'zh')
assert.equal(resolveLocale('en', ['zh-CN'], 'zh-CN'), 'en')

// Missing or unrecognized stored preference falls back to browser language
assert.equal(resolveLocale(null, ['en-US'], 'en-US'), 'en')
assert.equal(resolveLocale(null, ['zh-CN'], 'zh-CN'), 'zh')
assert.equal(resolveLocale('fr', ['en-GB'], 'en-GB'), 'en')
assert.equal(resolveLocale(null, ['ja-JP'], 'ja-JP'), 'en')
assert.equal(resolveLocale(null, [], ''), 'zh')

// Data generator button wording contract
assert.equal(PAGE_MESSAGES_ZH['ies.data.insert_generator'], '生成数据序列')
assert.equal(PAGE_MESSAGES_EN['ies.data.insert_generator'], 'Generate data series')

// R3: unified translateError prefers message_key over raw Chinese detail across locales
{
  const prev = getLocale()
  const prevDoc = globalThis.document
  const prevWin = globalThis.window
  globalThis.document = { documentElement: { lang: '' } }
  const err = new ApiError(400, {
    code: 'PROJ-PLAN-002',
    message_key: 'ies.diag.planning.missing_finance_config',
    severity: 'error',
    blocking: false,
    params: { detail: '项目尚未生成 EffectiveFinanceConfig', raw_detail: '项目尚未生成 EffectiveFinanceConfig' },
  })
  try {
    globalThis.window = { localStorage: { getItem: () => 'en' } }
    initializeLocale()
    assert.equal(
      translateError(err),
      'Set a valid financial configuration for the project before saving planning configuration.',
    )
    globalThis.window = { localStorage: { getItem: () => 'zh' } }
    initializeLocale()
    assert.equal(translateError(err), '保存规划配置前，请先为项目设置有效的财务配置')
  } finally {
    globalThis.window = { localStorage: { getItem: () => prev } }
    initializeLocale()
    if (prevDoc === undefined) delete globalThis.document
    else globalThis.document = prevDoc
    if (prevWin === undefined) delete globalThis.window
    else globalThis.window = prevWin
  }
}

console.log('[PASS] i18n browser-language default & stored-preference override')
