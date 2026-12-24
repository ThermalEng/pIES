// pIES-Market 纯静态目录页 Playwright E2E 验收:
// - 消费 build_index 生成产物（./index.json, ies.market-index@1.0.0）
// - 双种子制品（ies.device.solar_pv_sample + ies.evaluator.sample_carbon）渲染与双语切换
// - 设备分类二级筛选、规格与种子、画廊、双语文档与关键词搜索
// - 详情弹窗展示 consumes/produces 与安全 textContent README 渲染
// - 真实离线包下载字节 SHA-256 与页面展示 sha256 一致
// - ./index.json 返回 500 时显式展示错误告警（不伪装为空列表）

import { createHash } from 'node:crypto'
import { createReadStream, promises as fs } from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test } from '@playwright/test'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.md': 'text/plain; charset=utf-8',
  '.yaml': 'text/yaml; charset=utf-8',
  '.yml': 'text/yaml; charset=utf-8',
  '.zip': 'application/zip',
  '.svg': 'image/svg+xml',
}

async function startStaticServer(rootDir) {
  const resolvedRoot = path.resolve(rootDir)
  const server = http.createServer(async (req, res) => {
    try {
      const reqUrl = new URL(req.url ?? '/', 'http://127.0.0.1')
      let relPath = decodeURIComponent(reqUrl.pathname).replace(/^\/+/, '')
      if (!relPath) relPath = 'index.html'
      const candidate = path.resolve(resolvedRoot, relPath)
      if (candidate !== resolvedRoot && !candidate.startsWith(resolvedRoot + path.sep)) {
        res.statusCode = 403
        res.end('Forbidden')
        return
      }
      const stat = await fs.stat(candidate)
      if (!stat.isFile()) {
        res.statusCode = 404
        res.end('Not found')
        return
      }
      const ext = path.extname(candidate).toLowerCase()
      res.setHeader('Content-Type', CONTENT_TYPES[ext] ?? 'application/octet-stream')
      res.setHeader('Content-Length', String(stat.size))
      createReadStream(candidate).pipe(res)
    } catch {
      res.statusCode = 404
      res.end('Not found')
    }
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const addr = server.address()
  return {
    baseUrl: `http://127.0.0.1:${addr.port}`,
    close: () => new Promise((resolve, reject) => server.close((err) => (err ? reject(err) : resolve()))),
  }
}

async function sha256OfStream(stream) {
  const hash = createHash('sha256')
  for await (const chunk of stream) {
    hash.update(chunk)
  }
  return hash.digest('hex')
}

test.describe('pIES-Market static site', () => {
  let serverHandle = null
  let baseUrl = process.env.MARKET_SITE_URL ?? ''

  test.beforeAll(async () => {
    if (!baseUrl) {
      const distDir = process.env.MARKET_DIST_DIR ?? path.resolve(__dirname, '../../dist')
      serverHandle = await startStaticServer(distDir)
      baseUrl = serverHandle.baseUrl
    }
  })

  test.afterAll(async () => {
    if (serverHandle) await serverHandle.close()
  })

  test('renders seed artifacts, filters/searches, verifies README and real download sha256', async ({ page }) => {
    const errors = []
    page.on('pageerror', (err) => errors.push(err.message))

    await page.goto(baseUrl)

    // 1. 双种子制品渲染
    const solarReleases = page.locator('.market-card[data-artifact-id="ies.device.solar_pv_sample"]')
    const carbonReleases = page.locator('.market-card[data-artifact-id="ies.evaluator.sample_carbon"]')
    const solarCard = solarReleases.filter({ has: page.getByText('r4', { exact: true }) })
    const carbonCard = carbonReleases.filter({ has: page.getByText('v1.3.0', { exact: true }) })
    await expect(solarCard).toBeVisible()
    await expect(carbonCard).toBeVisible()
    const summary = carbonCard.getByTestId('card-indicators-summary')
    await expect(summary).toContainText('外购总电量 (kWh)')
    await expect(solarCard.getByTestId('card-indicators-summary')).toHaveCount(0)

    // 2. 顶栏导航与中英文切换
    const header = page.getByRole('banner')
    const nav = header.getByRole('navigation', { name: 'External links' })
    const github = nav.getByRole('link', { name: 'GitHub', exact: true })
    const languages = header.getByRole('group', { name: 'Language switch' })
    const zh = languages.getByRole('button', { name: '中文' })
    const en = languages.getByRole('button', { name: 'English' })
    const expectHeader = async (lang: 'zh' | 'en') => {
      const home = nav.getByRole('link', { name: lang === 'zh' ? 'pIES 官网' : 'pIES Website', exact: true })
      await expect(home).toHaveAttribute('href', `https://pies.maopao.fun/${lang}/`)
      await expect(github).toHaveAttribute('href', 'https://github.com/ThermalEng/pIES-Market')
      for (const link of [home, github]) {
        await expect(link).toBeVisible()
        await expect(link).toHaveAttribute('target', '_blank')
        await expect(link).toHaveAttribute('rel', /\bnoopener\b/)
        await expect(link).toHaveAttribute('rel', /\bnoreferrer\b/)
      }
      await expect(zh).toHaveAttribute('aria-pressed', String(lang === 'zh'))
      await expect(en).toHaveAttribute('aria-pressed', String(lang === 'en'))
    }
    await expectHeader('zh')
    await page.keyboard.press('Tab')
    await expect(nav.getByRole('link', { name: 'pIES 官网' })).toBeFocused()
    await page.keyboard.press('Tab')
    await expect(github).toBeFocused()
    await en.click()
    await expectHeader('en')
    await expect(page.locator('html')).toHaveAttribute('lang', 'en-US')
    await expect(solarCard.getByText('Device Model', { exact: true })).toBeVisible()
    await expect(carbonCard.getByText('Evaluator', { exact: true })).toBeVisible()
    await expect(summary).toContainText('Total CO2 Emissions (tCO2)')
    await carbonCard.locator('[data-action="details"]').click()
    const indicators = page.locator('#modal-indicators')
    await expect(indicators).toContainText('Declared Indicators')
    await expect(indicators).toContainText('Total Grid Import Energy')
    await page.locator('#modal-close').click()
    await zh.click()
    await expectHeader('zh')
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await expect(solarCard.getByText('设备模型', { exact: true })).toBeVisible()

    // 3. 分类筛选与关键词搜索
    await page.locator('.market-filter-btn[data-kind="device_model"]').click()
    await expect(solarCard).toBeVisible()
    await expect(carbonCard).toBeHidden()

    await page.locator('.market-filter-btn[data-kind="evaluator"]').click()
    await expect(carbonCard).toBeVisible()
    await expect(solarCard).toBeHidden()

    await page.locator('.market-filter-btn[data-kind="all"]').click()
    await page.locator('#search-input').fill('solar')
    await expect(solarCard).toBeVisible()
    await expect(carbonCard).toBeHidden()

    await page.locator('#search-input').fill('not-matching-anything')
    await expect(page.locator('.market-card')).toHaveCount(0)
    await expect(page.locator('#empty-box')).toBeVisible()
    await expect(page.locator('#status-alert')).toBeHidden()

    await page.locator('#search-input').fill('total_grid_import_kwh')
    await expect(page.locator('.market-card')).toHaveCount(1)
    await expect(carbonCard).toBeVisible()

    await page.locator('#search-input').fill('')
    await expect(solarCard).toBeVisible()
    await expect(carbonCard).toBeVisible()

    // 4. 详情弹窗与安全 README 展示
    const indexRes = await page.request.get(`${baseUrl}/index.json`)
    expect(indexRes.ok()).toBe(true)
    const indexJson = await indexRes.json()
    const carbonEntry = indexJson.artifacts.find((a) => a.id === 'ies.evaluator.sample_carbon' && a.version === '1.3.0')
    expect(carbonEntry).toBeTruthy()

    await carbonCard.locator('[data-action="details"]').click()
    const modal = page.locator('#artifact-modal')
    await expect(modal).toBeVisible()
    await expect(page.locator('#modal-id')).toHaveText('ies.evaluator.sample_carbon')
    await expect(indicators).toContainText('评价指标目录')
    await expect(indicators.locator('tbody tr')).toHaveCount(2)
    for (const indicator of carbonEntry.indicators) {
      const row = indicators.locator('tbody tr').filter({ hasText: indicator.id })
      await expect(row).toContainText(indicator.label.zh_cn)
      await expect(row).toContainText(indicator.unit)
    }
    if (Array.isArray(carbonEntry.consumes) && carbonEntry.consumes.length > 0) {
      await expect(page.locator('#modal-consumes-list')).toContainText(carbonEntry.consumes[0])
    }
    if (Array.isArray(carbonEntry.produces) && carbonEntry.produces.length > 0) {
      await expect(page.locator('#modal-produces-list')).toContainText(carbonEntry.produces[0])
    }
    const readmeRes = await page.request.get(`${baseUrl}/${carbonEntry.readme_zh_url}`)
    expect(readmeRes.ok()).toBe(true)
    await expect.poll(() => page.locator('#modal-readme-body').textContent()).toBe(await readmeRes.text())
    await page.locator('#modal-close').click()
    await expect(modal).toBeHidden()

    // 5. 真实下载文件字节 SHA-256 与页面展示 sha256 一致
    for (const [id, card] of [
      ['ies.device.solar_pv_sample', solarCard],
      ['ies.evaluator.sample_carbon', carbonCard],
    ]) {
      const displayedSha = (await card.locator('[data-testid="card-sha256"]').textContent())?.trim() ?? ''
      expect(displayedSha).toMatch(/^[0-9a-f]{64}$/)
      const [download] = await Promise.all([
        page.waitForEvent('download'),
        card.locator('[data-action="download"]').click(),
      ])
      const stream = await download.createReadStream()
      expect(stream).not.toBeNull()
      const actualSha = await sha256OfStream(stream)
      expect(actualSha, `downloaded sha256 mismatch for ${id}`).toBe(displayedSha)
    }

    // Official ies artifacts without configured email must not render empty maintainer link
    await expect(solarCard.locator('[data-testid="maintainer-email"]')).toHaveCount(0)

    expect(errors).toEqual([])
  })

  test('filters devices by category and renders r4 specs, artwork and localized documents', async ({ page }) => {
    await page.goto(baseUrl)
    const index = await (await page.request.get(`${baseUrl}/index.json`)).json()
    const pv = index.artifacts.find((a) => a.id === 'ies.device.solar_pv_sample' && a.revision === 4)
    const card = page.locator(`.market-card[data-artifact-id="${pv.id}"]`).filter({
      has: page.getByText('r4', { exact: true }),
    })
    await page.locator('.market-filter-btn[data-kind="device_model"]').click()
    await page.locator('[data-category="storage"]').click()
    await expect(page.locator('.market-card[data-artifact-id="ies.device.battery"]')).toBeVisible()
    await expect(card).toBeHidden()
    await page.locator('[data-category="generation"]').click()
    await expect(card.getByTestId('card-device-summary')).toContainText('rated_capacity_kwp=100kWp')
    await expect(card.locator('img')).toHaveAttribute('src', pv.media[0].url)

    for (const lang of ['zh', 'en']) {
      await page.locator(`#lang-${lang}`).click()
      await card.locator('[data-action="details"]').click()
      const summary = page.locator('#modal-device-summary')
      await expect(summary).toContainText('solar_irradiance')
      await expect(summary).toContainText('W/m2')
      await expect(summary).toContainText('electric_out')
      await expect(summary).toContainText('rated_capacity_kwp')
      await expect(summary).not.toContainText('data/typical_solar_1h.data.csv')
      const image = page.locator('#modal-media img')
      await expect(image).toHaveAttribute('alt', pv.media[0].caption[lang === 'zh' ? 'zh_cn' : 'en_us'])
      await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0)
      for (const doc of ['readme', 'changelog']) {
        if (doc === 'changelog') await page.locator('#modal-doc-tab-changelog').click()
        await expect(page.locator(`#modal-doc-tab-${doc}`)).toHaveAttribute('aria-pressed', 'true')
        const path = pv[lang === 'zh' ? `${doc}_zh_url` : `${doc}_url`]
        const response = await page.request.get(`${baseUrl}/${path}`)
        expect(response.ok()).toBe(true)
        const body = page.locator('#modal-readme-body')
        await expect.poll(() => body.textContent()).toBe(await response.text())
        await expect(body.locator('*')).toHaveCount(0)
      }
      await page.locator('#modal-close').click()
    }
  })

  test('renders clickable mailto link when maintainer_email is present', async ({ page }) => {
    await page.route('**/index.json', async (route) => {
      const response = await route.fetch()
      const data = await response.json()
      data.artifacts = data.artifacts.map((item) =>
        item.id === 'ies.device.solar_pv_sample'
          ? { ...item, maintainer_email: 'maintainer@example.org' }
          : item,
      )
      await route.fulfill({
        status: 200,
        contentType: 'application/json; charset=utf-8',
        body: JSON.stringify(data),
      })
    })

    await page.goto(baseUrl)
    const solarCard = page.locator('.market-card[data-artifact-id="ies.device.solar_pv_sample"]').first()
    const cardLink = solarCard.locator('[data-testid="maintainer-email"]')
    await expect(cardLink).toBeVisible()
    await expect(cardLink).toHaveText('maintainer@example.org')
    await expect(cardLink).toHaveAttribute('href', 'mailto:maintainer@example.org')

    await solarCard.locator('[data-action="details"]').click()
    const modalLink = page.locator('#modal-meta [data-testid="maintainer-email"]')
    await expect(modalLink).toBeVisible()
    await expect(modalLink).toHaveAttribute('href', 'mailto:maintainer@example.org')
    await page.locator('#modal-close').click()
  })

  test('shows explicit error state when index.json returns 500', async ({ page }) => {
    await page.route('**/index.json', (route) =>
      route.fulfill({
        status: 500,
        contentType: 'text/plain',
        body: 'Internal Server Error',
      }),
    )

    await page.goto(baseUrl)

    const alert = page.locator('#status-alert')
    await expect(alert).toBeVisible()
    await expect(alert).toContainText('500')
    await expect(page.locator('#empty-box')).toBeHidden()
    await expect(page.locator('.market-card')).toHaveCount(0)
  })

  test('renders multi-region regional_economics_summary badges on cards and per-region blocks in modal', async ({ page }) => {
    const errors = []
    page.on('pageerror', (err) => errors.push(err.message))

    await page.route('**/index.json', async (route) => {
      const response = await route.fetch()
      const data = await response.json()
      data.artifacts = data.artifacts.map((item) =>
        item.id === 'ies.device.solar_pv_sample'
          ? {
              ...item,
              device_summary: {
                ...item.device_summary,
                has_economics: true,
                economics_summary: null,
                supported_regions: ['CN-Mainland', 'US'],
                regional_economics_summary: {
                  'CN-Mainland': {
                    currency: 'CNY',
                    price_basis: 'tax_inclusive',
                    construction: [
                      {
                        id: 'capex',
                        linear: [{ property: 'rated_capacity_kwp', unit_cost: { value: '3500', unit: 'CNY/kW' } }],
                      },
                    ],
                  },
                  US: {
                    currency: 'USD',
                    price_basis: 'tax_exclusive',
                    construction: [
                      {
                        id: 'capex',
                        linear: [{ property: 'rated_capacity_kwp', unit_cost: { value: '900', unit: 'USD/kW' } }],
                      },
                    ],
                  },
                },
              },
            }
          : item,
      )
      await route.fulfill({
        status: 200,
        contentType: 'application/json; charset=utf-8',
        body: JSON.stringify(data),
      })
    })

    await page.goto(baseUrl)
    const solarCard = page.locator('.market-card[data-artifact-id="ies.device.solar_pv_sample"]').first()
    await expect(solarCard).toBeVisible()
    await expect(solarCard.getByText('CN-Mainland', { exact: true })).toBeVisible()
    await expect(solarCard.getByText('US', { exact: true })).toBeVisible()
    await expect(solarCard).toContainText('[CN-Mainland] rated_capacity_kwp: 3500 CNY/kW')

    await solarCard.locator('[data-action="details"]').click()
    const modalSummary = page.locator('#modal-device-summary')
    await expect(modalSummary).toContainText('CN-Mainland · CNY · tax_inclusive')
    await expect(modalSummary).toContainText('US · USD · tax_exclusive')
    await expect(modalSummary).toContainText('3500 CNY/kW')
    await expect(modalSummary).toContainText('900 USD/kW')
    await page.locator('#modal-close').click()

    expect(errors).toEqual([])
  })
})
