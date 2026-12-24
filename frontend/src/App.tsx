/**
 * 应用路由表与外壳布局。
 *
 * 路由:
 *   /login          登录页(已登录则重定向首页)
 *   /               项目列表
 *   /projects/:id   项目工作台
 *   /admin/users    账号管理(管理员)
 *   /admin/audit    审计日志(管理员,只读)
 *   /settings       系统设置(管理员)
 *   /help/*         帮助中心(一級菜单最后一项, 在应用外壳内)
 *   *               404
 *
 * 页面组件约定(路径即约定,不得改名):
 *   src/pages/LoginPage.tsx         默认导出登录组件
 *   src/pages/ProjectListPage.tsx   默认导出项目列表组件
 *   src/pages/WorkbenchPage.tsx     默认导出工作台组件(useParams 取 :id)
 *   src/pages/HelpPage.tsx          默认导出帮助中心组件
 *   src/pages/SettingsPage.tsx      默认导出设置组件
 *
 * 已发版页面按约定路径惰性加载(代码分割); 模块缺失或分块加载失败均显示
 * 可见错误与重试, 不再假设未来占位页。
 */

import { Suspense, lazy, useEffect, useState } from 'react'
import type { ComponentType, ReactNode } from 'react'
import {
  Link,
  Navigate,
  NavLink,
  Outlet,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useOutletContext,
} from 'react-router-dom'

import { getMe, logout, refreshSession, startSessionActivity } from './features/auth'
import { getSystemUpdateStatus } from './features/admin'
import type { SystemUpdateStatusDto } from './features/admin'
import { hasSession, setUnauthorizedHandler } from './shared/http'
import { BrandMark } from './components/BrandMark'
import { ThemeToggle } from './components/ThemeToggle'
import { errorMessage, useI18n } from './i18n'
import { Alert, Button, Icon, PageLoadError, Spinner } from './components/ui'
import type { User } from './types'

/** 已发版页面模块(见文件头注释),惰性加载做代码分割。 */
const pageLoaders = import.meta.glob<{ default: ComponentType }>('./pages/*.tsx')

/** 惰性加载已发版页面; 模块缺失或分块加载失败均显示可见错误与重试。 */
function lazyPage(name: string) {
  return lazy(async () => {
    const loader = pageLoaders[`./pages/${name}.tsx`]
    if (!loader) return { default: PageLoadError }
    try {
      return await loader()
    } catch {
      // 构建产物更新后旧 chunk 哈希失效等: 显示可重试错误页, 而非永久"加载中"
      return { default: PageLoadError }
    }
  })
}

const LoginPage = lazyPage('LoginPage')
const ProjectListPage = lazyPage('ProjectListPage')
const WorkbenchPage = lazyPage('WorkbenchPage')
const HelpPage = lazyPage('HelpPage')
const SettingsPage = lazyPage('SettingsPage')
const AdminUsersPage = lazyPage('AdminUsersPage')
const CustomizationPage = lazyPage('CustomizationPage')
const ArtifactDetailPage = lazyPage('ArtifactDetailPage')

/** 整页加载指示(路由切换 Suspense 兜底)。 */
function PageLoading() {
  const { t } = useI18n()
  return (
    <div className="ies-page-placeholder" role="status" aria-label={t('ies.common.loading')}>
      <Spinner size="lg" />
    </div>
  )
}

/** 认证守卫:无会话标记跳登录(权威校验由后端完成,401 由 client 统一处理)。 */
function RequireAuth({ children }: { children: ReactNode }) {
  const location = useLocation()
  if (!hasSession()) {
    return <Navigate to="/login" replace state={{ from: `${location.pathname}${location.search}${location.hash}` }} />
  }
  return <>{children}</>
}

/** 公开页守卫:已登录访问 /login 时重定向首页。 */
function PublicOnly({ children }: { children: ReactNode }) {
  if (hasSession()) {
    return <Navigate to="/" replace />
  }
  return <>{children}</>
}

/** 管理员页守卫: 依据外壳已加载的当前用户角色判定(权威校验仍由后端完成)。 */
function RequireAdmin({ children }: { children: ReactNode }) {
  const { isAdmin } = useOutletContext<{ isAdmin: boolean | null }>()
  if (isAdmin === null) return <PageLoading />
  if (!isAdmin) return <Navigate to="/" replace />
  return <>{children}</>
}

/** 应用外壳:顶栏(品牌/导航/语言/退出)+ 内容出口。 */
function AppShell() {
  const { t, locale, setLocale } = useI18n()
  const navigate = useNavigate()
  const location = useLocation()
  const [currentUser, setCurrentUser] = useState<User | null>(null)
  const [userLoaded, setUserLoaded] = useState(false)
  const [logoutError, setLogoutError] = useState<string | null>(null)
  const [sessionError, setSessionError] = useState<string | null>(null)
  const [updateBanner, setUpdateBanner] = useState<SystemUpdateStatusDto | null>(null)
  const [dismissedUpdateTag, setDismissedUpdateTag] = useState<string>(() => {
    try {
      return window.localStorage.getItem('pies.dismissed_update_tag') || ''
    } catch {
      return ''
    }
  })

  // 会话失效(401)统一处理:清除会话并跳转登录页
  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (location.pathname !== '/login') {
        navigate('/login', { replace: true, state: { reason: 'expired' } })
      }
    })
    return () => setUnauthorizedHandler(null)
  }, [navigate, location.pathname])

  // 加载当前用户角色, 用于管理员导航/页面守卫(后端 403 为权威闸门)
  useEffect(() => {
    let cancelled = false
    getMe()
      .then((u) => {
        if (!cancelled) {
          setCurrentUser(u)
          setUserLoaded(true)
        }
      })
      .catch(() => {
        if (!cancelled) setUserLoaded(true)
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    // 外壳已由 RequireAuth 挂载；续期只响应真实用户交互，不把后台轮询视为活跃。
    return startSessionActivity(refreshSession, (error) => {
      setSessionError(error === null ? null : errorMessage(error))
    })
  }, [])

  const isAdmin = userLoaded ? currentUser?.role === 'admin' : null

  // 仅交互式管理员在后台低频检测新版本（断网或失败静默忽略，不打扰业务操作）
  useEffect(() => {
    if (isAdmin !== true) return
    let cancelled = false
    getSystemUpdateStatus()
      .then((res) => {
        if (!cancelled && res.update_available && res.latest_tag) {
          setUpdateBanner(res)
        }
      })
      .catch(() => {
        // 离线/内网静默容错
      })
    return () => {
      cancelled = true
    }
  }, [isAdmin])

  const handleDismissUpdate = (tag: string) => {
    setDismissedUpdateTag(tag)
    try {
      window.localStorage.setItem('pies.dismissed_update_tag', tag)
    } catch {
      // ignore storage errors
    }
  }

  const showUpdateBanner =
    isAdmin === true &&
    updateBanner !== null &&
    updateBanner.update_available &&
    Boolean(updateBanner.latest_tag) &&
    updateBanner.latest_tag !== dismissedUpdateTag &&
    location.pathname !== '/settings'

  const handleLogout = () => {
    setLogoutError(null)
    void logout().then(() => {
      navigate('/login', { replace: true })
    }).catch((err: unknown) => setLogoutError(errorMessage(err)))
  }

  const toggleLocale = () => {
    setLocale(locale === 'zh' ? 'en' : 'zh')
  }

  return (
    <div className="ies-app">
      <header className="ies-topbar">
        <Link to="/" className="ies-topbar__brand" aria-label={t('ies.nav.app_title')}>
          <BrandMark className="ies-topbar__brand-mark" />
          <span className="ies-topbar__brand-name">{t('ies.nav.app_title')}</span>
        </Link>
        <nav className="ies-topbar__nav" aria-label={t('ies.nav.projects')}>
          <NavLink
            to="/"
            end
            className={({ isActive }) =>
              `ies-topbar__link${isActive || location.pathname.startsWith('/projects/') ? ' ies-topbar__link--active' : ''}`
            }
          >
            {t('ies.nav.projects')}
          </NavLink>
          <NavLink to="/custom" className="ies-topbar__link">
            {t('ies.nav.custom')}
          </NavLink>
          {isAdmin === true ? (
            <NavLink to="/admin/users" className="ies-topbar__link">
              {t('ies.nav.accounts')}
            </NavLink>
          ) : null}
          <NavLink to="/settings" className="ies-topbar__link">
            {t('ies.nav.settings')}
          </NavLink>
          <NavLink to="/help" className="ies-topbar__link">
            {t('ies.nav.help')}
          </NavLink>
        </nav>
        <div className="ies-topbar__spacer" />
        <div className="ies-topbar__actions">
          <Button variant="ghost" size="sm" onClick={toggleLocale} aria-label={t('ies.nav.language')}>
            {locale === 'zh' ? 'EN' : '中文'}
          </Button>
          <ThemeToggle />
          <Button variant="secondary" size="sm" onClick={handleLogout}>
            <Icon name="logout" size={14} />
            {t('ies.nav.logout')}
          </Button>
        </div>
      </header>
      <main className="ies-app__main">
        <div className="ies-content">
          {logoutError !== null ? <Alert variant="error">{logoutError}</Alert> : null}
          {sessionError !== null ? <Alert variant="error">{sessionError}</Alert> : null}
          {showUpdateBanner && updateBanner?.latest_tag ? (
            <div className="ies-update-banner" data-testid="system-update-banner">
              <Alert variant="info">
                <div className="ies-update-banner__row">
                  <span>
                    {locale === 'zh'
                      ? `发现 pIES 新版本 ${updateBanner.latest_tag}（当前 v${updateBanner.current_version}），可前往系统设置查看详情并一键升级。`
                      : `A new pIES release ${updateBanner.latest_tag} is available (current v${updateBanner.current_version}). Open Settings to view details and upgrade.`}
                  </span>
                  <div className="ies-update-banner__actions">
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => navigate('/settings#system-update')}
                    >
                      {locale === 'zh' ? '前往设置更新' : 'Open Update Settings'}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => handleDismissUpdate(updateBanner.latest_tag!)}
                    >
                      {locale === 'zh' ? '忽略此版本' : 'Dismiss'}
                    </Button>
                  </div>
                </div>
              </Alert>
            </div>
          ) : null}
          <Outlet context={{ isAdmin }} />
        </div>
      </main>
    </div>
  )
}

/** 404 页面。 */
function NotFoundPage() {
  const { t } = useI18n()
  return (
    <div className="ies-page-placeholder">
      <h1 className="ies-page-title">{t('ies.common.page_not_found')}</h1>
      <Link to="/" className="ies-btn ies-btn--primary">
        {t('ies.common.back_home')}
      </Link>
    </div>
  )
}

/** 路由表。 */
export default function App() {
  return (
    <Suspense fallback={<PageLoading />}>
      <Routes>
        <Route
          path="/login"
          element={
            <PublicOnly>
              <LoginPage />
            </PublicOnly>
          }
        />
        {/* 应用外壳(需登录) */}
        <Route
          element={
            <RequireAuth>
              <AppShell />
            </RequireAuth>
          }
        >
          <Route path="/" element={<ProjectListPage />} />
          {/* 自定义: 用户模型模板管理(一级菜单) */}
          <Route path="/custom" element={<CustomizationPage />} />
          <Route path="/custom/artifacts/:kind/:artifactId" element={<ArtifactDetailPage />} />
          <Route path="/customization" element={<Navigate to="/custom" replace />} />
          <Route path="/projects/:id/*" element={<WorkbenchPage />} />
          <Route
            path="/admin/users"
            element={
              <RequireAdmin>
                <AdminUsersPage />
              </RequireAdmin>
            }
          />
          <Route
            path="/admin"
            element={
              <RequireAdmin>
                <Navigate to="/custom?tab=admin" replace />
              </RequireAdmin>
            }
          />
          <Route
            path="/admin/ecosystem"
            element={
              <RequireAdmin>
                <Navigate to="/custom?tab=admin" replace />
              </RequireAdmin>
            }
          />
          <Route
            path="/admin/audit"
            element={
              <RequireAdmin>
                <Navigate to="/settings?tab=audit" replace />
              </RequireAdmin>
            }
          />
          <Route path="/settings" element={<SettingsPage />} />
          {/* 帮助中心(一級菜单最后一项, 在应用外壳内, 无需返回应用按钮)。
              RR-P2-10: 显式 lang/pageId 段路由 */}
          <Route path="/help" element={<HelpPage />} />
          <Route path="/help/:lang" element={<HelpPage />} />
          <Route path="/help/:lang/:pageId" element={<HelpPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </Suspense>
  )
}
