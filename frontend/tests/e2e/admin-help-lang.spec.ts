// QA-E2E-01 场景 7-11(13.3):
//   7. 管理员: 用户管理(停用/启用) + 存储健康
//   8. 帮助中心: 三个一级文档入口、Markdown 表格/代码、章节跳转和返回
//   9. 帮助章节深链接 + 刷新保持
//   10. 语言切换(zh/en)与缺失翻译提示
//   11. 桌面/移动视口 + 键盘焦点
//
// 前置: global-setup 已确保 admin 首登改密完成(E2E_ADMIN_PASSWORD)。
// 场景 7 用户管理: 用 admin 停用/启用一个独立用户(UI)。

import { test, expect } from '@playwright/test'
import type { Page, BrowserContext } from '@playwright/test'
import { createSession, loginViaUI, uniqueName, strongPassword } from './fixtures'
import { createEngineer } from './setup/api'

// ---------------------------------------------------------------------------
// 场景 7: 管理员用户切换 + 存储健康
// ---------------------------------------------------------------------------

test.describe('场景 7: 管理员', () => {
  const adminPassword = process.env.E2E_ADMIN_PASSWORD ?? 'Pies-Admin-2026!'

  for (const [path, tab] of [['/settings?tab=audit', '审计日志'], ['/custom?tab=admin', '源与审批']]) {
    test(`从书签登录后返回${tab}`, async ({ page }) => {
      await loginViaUI(page, 'admin', adminPassword, path)
      await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true')
    })
  }

  test('停用/启用用户并查看存储健康', async ({ browser }) => {
    // 独立目标用户
    const targetUser = uniqueName('es-admin-tgt')
    const targetPassword = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    const created = await createEngineer(apiCtx.request, targetUser, targetPassword)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, 'admin', adminPassword)

    // 管理员兼任工程师(二合一): 默认进入本人项目列表(/), 顶栏同时提供“项目列表”与“账号管理”等管理入口
    await expect(page).toHaveURL(/\/$/)
    const topNav = page.getByRole('navigation', { name: /项目工作台|Project Workspace/i })
    await expect(topNav.getByRole('link', { name: /项目工作台|Project Workspace/i })).toHaveCount(1)
    await expect(page.getByRole('button', { name: /新建项目|New project/i }).first()).toBeVisible()

    // 7a0. 管理员可直接创建并删除本人项目
    const adminProjName = uniqueName('QA 管理员自有项目')
    await page.getByRole('button', { name: /新建项目|New project/i }).first().click()
    await page.getByLabel(/名称|Name/i).fill(adminProjName)
    await page.locator('#pp-create-start-year').fill('2026')
    await page.locator('#pp-create-operation-years').fill('2')
    await page.getByRole('button', { name: /确认|Confirm/i }).click()
    await expect(page.getByText(adminProjName)).toBeVisible({ timeout: 10_000 })
    const adminProjRow = page.locator('tr', { hasText: adminProjName })
    await adminProjRow.getByRole('button', { name: /删除|Delete/i }).click()
    const delDialog = page.getByRole('dialog')
    await expect(delDialog).toBeVisible()
    await delDialog.getByRole('button', { name: /^删除$|^Delete$/i }).click()
    await expect(page.getByText(adminProjName)).toHaveCount(0, { timeout: 10_000 })

    // 切换到账号管理
    await topNav.getByText('账号管理').click()
    await expect(page).toHaveURL(/\/admin\/users$/)

    // 7a. 用户管理: 管理员行不展示停用/重置密码/删除按钮，普通工程师行正常操作
    const usersCard = page.locator('main').locator('div', { hasText: /用户管理|User management/i }).first()
    await expect(usersCard.getByText(targetUser)).toBeVisible({ timeout: 15_000 })
    const adminRow = usersCard.locator('tbody tr').filter({
      has: page.locator('td', { hasText: /^(管理员|Admin)$/ }),
    })
    await expect(adminRow).toHaveCount(1, { timeout: 15_000 })
    await expect(adminRow.getByRole('button')).toHaveCount(0)
    const row = usersCard.locator('tr', { hasText: targetUser })
    await row.getByRole('button', { name: /停用|Deactivate/i }).click()
    await expect(usersCard.getByText(/已停用账号|deactivated/i).first()).toBeVisible({ timeout: 10_000 })
    // 状态列变为停用
    await expect(row.getByText(/disabled|停用/i)).toBeVisible()

    // 7b. 重新启用
    await row.getByRole('button', { name: /启用|Reactivate/i }).click()
    await expect(usersCard.getByText(/已重新启用|reactivated/i).first()).toBeVisible({ timeout: 10_000 })

    // 7c. 存储健康: 在系统设置页查看
    await page.getByRole('navigation', { name: /项目工作台|Project Workspace/i }).getByText('系统设置').click()
    await expect(page).toHaveURL(/\/settings$/)
    const healthCard = page.locator('.ies-settings-grid').locator('div', { hasText: /服务健康|Service health/i }).first()
    await expect(healthCard).toBeVisible({ timeout: 15_000 })
    await expect(healthCard.getByText(/已用空间|Used/i)).toBeVisible({ timeout: 15_000 })
    await expect(healthCard.getByText(/对象数|Objects/i)).toBeVisible()

    session.assertNoErrors()
    await context.close()
  })
})

// ---------------------------------------------------------------------------
// 场景 8: 帮助中心 - 三个文档入口 + Markdown 渲染 + 章节跳转
// ---------------------------------------------------------------------------

test.describe('场景 8: 帮助中心', () => {
  test('三个一级文档入口、Markdown 表格/代码、章节跳转与返回', async ({ browser }) => {
    const username = uniqueName('es-help')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 顶部导航进入帮助中心(规范路由 /help, 无尾斜杠)
    await page.getByRole('navigation', { name: /项目工作台|Project Workspace/i }).getByText('帮助中心').click()
    await expect(page).toHaveURL(/\/help\/?$/)
    // 三个一级入口: 使用者指南 / 开发者指南 / 更新日志
    await expect(page.getByText('使用者指南').first()).toBeVisible()
    await expect(page.getByText('开发者指南').first()).toBeVisible()
    await expect(page.getByText('更新日志').first()).toBeVisible()

    // 进入设备模型 YAML(开发者指南下正式格式章节, 确有代码块与表格)
    await page.getByText('设备模型 YAML').first().click()
    // RR-P2-10: 规范 locale 为 zh-CN(manual/SUMMARY.zh-CN.md 登记), 不是 zh
    await expect(page).toHaveURL(/\/help\/zh-CN\/device-model-yaml$/i)

    // Markdown 内容渲染(标题 / 代码块真实内容, 非仅存在性)
    const content = page.locator('.ies-help__content')
    await expect(content).toBeVisible()
    await expect(content.locator('.ies-help__title, .ies-help__h1').first()).toBeVisible({ timeout: 10_000 })
    const codeBlock = content.locator('pre.ies-help__code').filter({ hasText: 'ies.device-model' }).first()
    await expect(codeBlock).toBeVisible()
    await expect(codeBlock).toContainText('ies.device-model')

    // 按内容定位目标表格，正文新增表格或调整顺序不影响渲染验收。
    const table = content.locator('table.ies-help__table').filter({
      has: page.getByRole('cell', { name: 'schema_version', exact: true }),
    })
    await expect(table).toBeVisible({ timeout: 10_000 })
    await expect(table).toContainText('schema_version')

    // 章节跳转(下一页)
    const nextBtn = page.getByRole('link', { name: /下一页|Next/i })
    await expect(nextBtn).toBeVisible()
    const urlBefore = page.url()
    await nextBtn.click()
    await expect(page).not.toHaveURL(urlBefore)

    // 返回(上一页)
    const prevBtn = page.getByRole('link', { name: /上一页|Previous/i })
    await expect(prevBtn).toBeVisible()
    await prevBtn.click()
    await expect(page).toHaveURL(urlBefore)

    // 返回应用(帮助页无专用返回按钮, 经顶部统一导航的项目列表入口返回)
    await page.getByRole('navigation', { name: /项目工作台|Project Workspace/i }).getByText(/项目工作台|Project Workspace/i).click()
    await expect(page).toHaveURL(/\/$/)

    session.assertNoErrors()
    await context.close()
  })
})

// ---------------------------------------------------------------------------
// 场景 9: 帮助章节深链接 + 刷新
// ---------------------------------------------------------------------------

test.describe('场景 9: 帮助深链接', () => {
  test('浏览全部发布章节，管道符正文不阻塞导航和刷新', async ({ page }) => {
    const session = await createSession(page, 'admin', process.env.E2E_ADMIN_PASSWORD ?? 'Pies-Admin-2026!')
    await page.goto('/help')
    await expect(page.locator('.ies-help__title')).toBeVisible()
    // 使用真实发布目录，不注入或替换 Markdown；无需创建账号或项目。
    const links = await page.locator('#help-nav .ies-help__nav-link').evaluateAll(
      (nodes) => nodes.map((node) => node.getAttribute('href')!),
    )
    expect(links.length).toBeGreaterThan(0)
    expect(links).toContain('/help/zh-CN/compatibility-and-migration')
    for (const href of links) {
      const link = page.locator('#help-nav').locator(`a[href="${href}"]`)
      const title = await link.innerText()
      await link.click()
      await expect(page).toHaveURL(new URL(href, page.url()).href)
      await expect(page.locator('.ies-help__title')).toHaveText(title)
      await expect(page.locator('.ies-help__markdown')).not.toBeEmpty()
      if (href.endsWith('/compatibility-and-migration')) {
        await expect(page.locator('.ies-help__markdown')).toContainText('ECO-COMPAT-001')
      }
    }
    // 实测触发卡死的装配格式章节，核对正文而非仅判断路由变化。
    await page.locator('#help-nav a[href$="/assembly-yaml"]').click()
    await expect(page.locator('.ies-help__markdown')).toContainText('purchase|sale')
    const chapterUrl = page.url()
    await page.reload()
    await expect(page).toHaveURL(chapterUrl)
    await expect(page.locator('.ies-help__markdown')).toContainText('purchase|sale')
    await expect(page.locator('table.ies-help__table').first()).toBeVisible()
    await expect(page.locator('pre.ies-help__code').first()).toBeVisible()
    session.assertNoErrors()
  })

  test('直接打开章节 URL 并刷新仍停留在同一章节', async ({ browser }) => {
    const username = uniqueName('es-deeplink')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 从帮助中心进入一个具体章节拿到 URL
    await page.getByRole('navigation', { name: /项目工作台|Project Workspace/i }).getByText('帮助中心').click()
    await page.getByText('快速开始').first().click()
    const chapterUrl = page.url()
    // RR-P2-10: 规范 locale 为 zh-CN
    expect(chapterUrl).toMatch(/\/help\/zh-CN\//)

    // 新标签页直接打开深链接(未登录也可读, 帮助中心独立无外壳)
    const page2 = await context.newPage()
    await page2.goto(chapterUrl)
    await expect(page2).toHaveURL(chapterUrl)
    const headingBefore = await page2.locator('.ies-help__title').first().textContent()
    await page2.reload()
    await expect(page2).toHaveURL(chapterUrl)
    const headingAfter = await page2.locator('.ies-help__title').first().textContent()
    expect(headingAfter).toBe(headingBefore)

    session.assertNoErrors()
    await context.close()
  })
})

// ---------------------------------------------------------------------------
// 场景 10: 语言切换
// ---------------------------------------------------------------------------

test.describe('场景 10: 语言切换', () => {
  test('切换中文/英文, 帮助中心跟随语言', async ({ browser }) => {
    const username = uniqueName('es-lang')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    // 先验证登录页密码框显隐切换(独立未登录上下文)
    const loginContext: BrowserContext = await browser.newContext()
    const loginPage: Page = await loginContext.newPage()
    await loginPage.goto('/login')
    const pwdInput = loginPage.locator('#login-password')
    await expect(pwdInput).toHaveAttribute('type', 'password')
    await pwdInput.fill('VisibleCheck1!')
    const toggleBtn = loginPage.getByRole('button', { name: /显示密码|Show password/i })
    await expect(toggleBtn).toHaveAttribute('aria-pressed', 'false')
    await toggleBtn.click()
    await expect(pwdInput).toHaveAttribute('type', 'text')
    await expect(pwdInput).toHaveValue('VisibleCheck1!')
    const hideBtn = loginPage.getByRole('button', { name: /隐藏密码|Hide password/i })
    await expect(hideBtn).toHaveAttribute('aria-pressed', 'true')
    await hideBtn.click()
    await expect(pwdInput).toHaveAttribute('type', 'password')
    await loginContext.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 10a. 顶部语言切换按钮: zh → EN
    const langBtn = page.getByRole('button', { name: /语言|Language/i })
    await expect(langBtn).toContainText('EN') // zh 下显示 EN
    await langBtn.click()
    const topNav = page.getByRole('navigation', { name: 'Project Workspace', exact: true })
    await expect(topNav.getByRole('link', { name: 'Project Workspace', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: /New project/i }).first()).toBeVisible()

    // 10b. 帮助中心(界面 en, manifest 已发布 en-US): 应展示英文三个一级入口与英文正文
    await topNav.getByRole('link', { name: 'Help Center', exact: true }).click()
    await expect(page).toHaveURL(/\/help\/?$/)
    await expect(page.getByText('User Guide').first()).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText('Developer Guide').first()).toBeVisible()
    await expect(page.getByText('Changelog').first()).toBeVisible()

    // 打开英文设备模型 YAML, 核对 URL、标题、代码块与表格渲染
    await page.getByText('Device Model YAML').first().click()
    await expect(page).toHaveURL(/\/help\/en-US\/device-model-yaml$/i)
    const content = page.locator('.ies-help__content')
    await expect(content.locator('.ies-help__title').first()).toHaveText('Device Model YAML')
    const codeBlock = content.locator('pre.ies-help__code').filter({ hasText: 'ies.device-model' }).first()
    await expect(codeBlock).toBeVisible()
    const table = content.locator('table.ies-help__table').filter({
      has: page.getByRole('cell', { name: 'schema_version', exact: true }),
    })
    await expect(table).toBeVisible()

    // 刷新仍保持英文章节
    await page.reload()
    await expect(page).toHaveURL(/\/help\/en-US\/device-model-yaml$/i)
    await expect(content.locator('.ies-help__title').first()).toHaveText('Device Model YAML')

    // 10c. 处于具名语言章节 URL 下直接切换顶部语言，帮助目录与正文应同步切换
    const switchToZh = page.getByRole('button', { name: /语言|Language/i })
    await expect(switchToZh).toContainText('中文')
    await switchToZh.click()
    await expect(page).toHaveURL(/\/help\/zh-CN\/device-model-yaml$/i)
    await expect(content.locator('.ies-help__title').first()).toHaveText('设备模型 YAML')
    await expect(page.getByText('开发者指南').first()).toBeVisible()

    // 切回英文，恢复 en-US 章节
    const switchToEn = page.getByRole('button', { name: /语言|Language/i })
    await expect(switchToEn).toContainText('EN')
    await switchToEn.click()
    await expect(page).toHaveURL(/\/help\/en-US\/device-model-yaml$/i)
    await expect(content.locator('.ies-help__title').first()).toHaveText('Device Model YAML')

    await page.getByRole('navigation', { name: 'Contents' })
      .getByRole('link', { name: 'Compatibility and Migration Policy', exact: true }).click()
    await expect(page).toHaveURL(/\/help\/en-US\/compatibility-and-migration$/)
    await expect(page.locator('.ies-help__markdown')).toContainText('ECO-COMPAT-001')

    // 英文 Assembly YAML 管道符章节渲染无阻塞
    await page.locator('#help-nav a[href="/help/en-US/assembly-yaml"]').click()
    await expect(page).toHaveURL(/\/help\/en-US\/assembly-yaml$/i)
    await expect(page.locator('.ies-help__markdown')).toContainText('purchase|sale')
    await expect(page.locator('table.ies-help__table').first()).toBeVisible()
    await expect(page.locator('pre.ies-help__code').first()).toBeVisible()

    session.assertNoErrors()
    await context.close()
  })

  test('首次访问按浏览器语言自动选择中英文，手动切换后优先记住用户偏好', async ({ browser }) => {
    // 1. 英文浏览器首次访问 -> 自动进入英文界面
    const enContext = await browser.newContext({ locale: 'en-US' })
    const enPage = await enContext.newPage()
    await enPage.goto('/login')
    await expect(enPage.locator('html')).toHaveAttribute('lang', 'en')
    await expect(enPage.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()

    // 手动切换为中文并刷新，应持久化记住用户偏好而不是被 en-US 浏览器覆盖
    await enPage.getByRole('button', { name: /语言|Language/i }).click()
    await expect(enPage.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await expect(enPage.getByRole('button', { name: '登 录', exact: true })).toBeVisible()
    await enPage.reload()
    await expect(enPage.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await expect(enPage.getByRole('button', { name: '登 录', exact: true })).toBeVisible()
    await enContext.close()

    // 2. 中文浏览器首次访问 -> 自动进入中文界面
    const zhContext = await browser.newContext({ locale: 'zh-CN' })
    const zhPage = await zhContext.newPage()
    await zhPage.goto('/login')
    await expect(zhPage.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await expect(zhPage.getByRole('button', { name: '登 录', exact: true })).toBeVisible()
    await zhContext.close()

    // 3. 其他非中文浏览器首次访问 -> 默认回退英文界面
    const otherContext = await browser.newContext({ locale: 'ja-JP' })
    const otherPage = await otherContext.newPage()
    await otherPage.goto('/login')
    await expect(otherPage.locator('html')).toHaveAttribute('lang', 'en')
    await expect(otherPage.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
    await otherContext.close()
  })
})

// ---------------------------------------------------------------------------
// 场景 11: 视口与键盘焦点
// ---------------------------------------------------------------------------

test.describe('场景 11: 视口与键盘', () => {
  test('桌面视口下项目列表键盘可达', async ({ browser }) => {
    const username = uniqueName('es-kbd')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 新建项目(创建后列表有行)
    const projectName = uniqueName('QA 键盘项目')
    await page.getByRole('button', { name: /新建项目|New project/i }).first().click()
    await page.getByLabel(/名称|Name/i).fill(projectName)
    await page.locator('#pp-create-start-year').fill('2026')
    await page.locator('#pp-create-operation-years').fill('2')
    await page.getByRole('button', { name: /确认|Confirm/i }).click()
    await expect(page.getByText(projectName)).toBeVisible()

    // 键盘焦点: Tab 到行(行 tabIndex=0), Enter 打开
    const row = page.locator('tr', { hasText: projectName })
    await row.focus()
    await expect(row).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    const projectId = page.url().match(/\/projects\/(\d+)\/tasks$/)![1]

    // 返回列表, 验证登录表单/对话框键盘可达
    await page.goto('/')
    await page.getByRole('button', { name: /新建项目|New project/i }).focus()
    await page.keyboard.press('Enter')
    await expect(page.getByLabel(/名称|Name/i)).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(page.getByLabel(/名称|Name/i)).not.toBeVisible()

    // Newly created projects have no calculation config; only this exact 404 is expected.
    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404 },
    ])
    await context.close()
  })

  test('移动视口下页面可滚动与导航', async ({ browser }) => {
    // 独立 context: 移动视口
    const context: BrowserContext = await browser.newContext({
      viewport: { width: 390, height: 844 },
      userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15',
    })
    const page: Page = await context.newPage()
    const session = await createSession(page, 'admin', process.env.E2E_ADMIN_PASSWORD ?? 'Pies-Admin-2026!')

    // 登录后项目列表在移动视口可见(顶部导航可点击)
    await expect(page.getByRole('navigation').first()).toBeVisible()
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    await page.getByRole('button', { name: '语言', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Import project package' })).toBeInViewport({ ratio: 1 })
    expect(await overflow()).toBe(0)
    await page.getByRole('link', { name: 'Settings', exact: true }).click()
    await expect(page).toHaveURL(/\/settings$/)
    await expect(page.getByTestId('mcp-skill-download')).toBeVisible()
    expect(await overflow()).toBe(0)
    const passwords = page.locator('.ies-settings-grid input[type="password"]')
    await expect(passwords).toHaveCount(3)
    for (const field of await passwords.all()) {
      await field.scrollIntoViewIfNeeded()
      await expect(field).toBeInViewport({ ratio: 1 })
    }
    const name = (await page.getByLabel(/Credential name/i).boundingBox())!
    const expiry = (await page.getByLabel(/Expiration/i).boundingBox())!
    expect(expiry.y).toBeGreaterThanOrEqual(name.y + name.height)
    await page.getByRole('button', { name: 'Language', exact: true }).click()
    // 打开帮助中心(移动端布局)
    await page.goto('/help/zh/')
    await expect(page.locator('.ies-help').first()).toBeVisible({ timeout: 10_000 })
    // 页面可滚动(内容高度 > 视口)
    const scrollable = await page.evaluate(() => document.documentElement.scrollHeight > window.innerHeight)
    expect(scrollable).toBe(true)

    session.assertNoErrors()
    await context.close()
  })
})
