/**
 * 系统设置页(/settings,默认导出 SettingsPage)。
 *
 * 当前能力(均复用既有 API 与消息键):
 *   - 语言偏好:切换 zh/en,持久化到 localStorage,与全局 I18nProvider 联动;
 *   - 修改密码:调用 POST /api/auth/change-password。后端在改密后轮换凭证版本,
 *     当前会话随即失效——下一次请求由全局 401 处理器(shared/http + App)引导重新登录,
 *     因此成功后仅提示(ies.auth.password_changed)并清空表单;
 *   - 安全设置(仅管理员): 自助注册开关
 *   - 服务健康(仅管理员):存储用量/对象数 + 健康状态
 *     (QA-E2E-01 场景 7: 管理员查看存储健康)。
 *   账号管理(用户列表/停用/重置密码/删除)已移至一级入口 /admin/users。
 */

import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { useOutletContext, useSearchParams } from 'react-router-dom'
import { AdminAuditPanel } from '../features/admin-audit'

import {
  buildMcpClientConfigJson,
  changePassword,
  createMcpToken,
  listMcpTokens,
  revokeMcpToken,
} from '../features/auth'
import type { McpToken, McpTokenCreateResult } from '../features/auth'
import {
  getAdminHealth,
  getSecuritySettings,
  getServiceVersion,
  getStorageStatus,
  setRegistrationEnabled,
  SystemUpdatePanel,
} from '../features/admin'
import type { StorageStatus } from '../features/admin'
import { BrandMark } from '../components/BrandMark'
import { errorMessage, useI18n } from '../i18n'
import { Alert, Badge, Button, Card, Checkbox, FormField, Input, Select, Tabs } from '../components/ui'
import { formatBytes } from '../lib/format'
import type { HealthStatus } from '../types'

type SettingsTab = 'general' | 'audit'

export default function SettingsPage() {
  const { t, locale, setLocale } = useI18n()
  const { isAdmin } = useOutletContext<{ isAdmin: boolean | null }>() as { isAdmin: boolean | null }
  const [searchParams, setSearchParams] = useSearchParams()
  const activeTab: SettingsTab =
    searchParams.get('tab') === 'audit' && isAdmin === true ? 'audit' : 'general'
  const setActiveTab = (next: SettingsTab) => {
    const updated = new URLSearchParams(searchParams)
    if (next === 'audit') updated.set('tab', 'audit')
    else updated.delete('tab')
    setSearchParams(updated, { replace: true })
  }

  // 修改密码
  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  // MCP 协同凭证
  const [mcpTokens, setMcpTokens] = useState<McpToken[]>([])
  const [mcpLoading, setMcpLoading] = useState(false)
  const [mcpError, setMcpError] = useState<string | null>(null)
  const [mcpNotice, setMcpNotice] = useState<string | null>(null)
  const [mcpName, setMcpName] = useState('')
  const [mcpExpiry, setMcpExpiry] = useState<'30' | '90' | 'never'>('90')
  const [mcpAllowSubmit, setMcpAllowSubmit] = useState(false)
  const [mcpCreating, setMcpCreating] = useState(false)
  const [mcpRevokingId, setMcpRevokingId] = useState<number | null>(null)
  const [createdMcp, setCreatedMcp] = useState<McpTokenCreateResult | null>(null)
  const [copiedField, setCopiedField] = useState<'token' | 'config' | null>(null)

  // 安全设置(管理员): 自助注册开关
  const [registrationEnabled, setRegistrationEnabledState] = useState<boolean | null>(null)
  const [securityError, setSecurityError] = useState<string | null>(null)
  const [securityBusy, setSecurityBusy] = useState(false)

  // 服务健康(管理员): 存储用量 + 健康状态
  const [storage, setStorage] = useState<StorageStatus | null>(null)
  const [health, setHealth] = useState<HealthStatus | null>(null)
  const [healthError, setHealthError] = useState<string | null>(null)
  const [healthBusy, setHealthBusy] = useState(false)
  const [serviceVersion, setServiceVersion] = useState<string | null>(null)

  /** 渲染后端诊断文案(共享 errorMessage:ApiError 走 translateError,其余兜底)。 */
  const errorText = (err: unknown): string => errorMessage(err)

  const loadSecuritySettings = () => {
    setSecurityError(null)
    getSecuritySettings()
      .then((s) => setRegistrationEnabledState(s.registration_enabled))
      .catch((err) => setSecurityError(errorText(err)))
  }

  const handleToggleRegistration = async (enabled: boolean) => {
    setSecurityBusy(true)
    setSecurityError(null)
    try {
      const result = await setRegistrationEnabled(enabled)
      setRegistrationEnabledState(result.registration_enabled)
    } catch (err) {
      setSecurityError(errorText(err))
    } finally {
      setSecurityBusy(false)
    }
  }

  const loadMcpTokens = () => {
    setMcpLoading(true)
    setMcpError(null)
    listMcpTokens()
      .then((items) => setMcpTokens(items))
      .catch((err) => setMcpError(errorText(err)))
      .finally(() => setMcpLoading(false))
  }

  useEffect(() => {
    loadMcpTokens()
    getServiceVersion()
      .then((ver) => setServiceVersion(ver))
      .catch(() => setServiceVersion(null))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (isAdmin !== true) return
    loadSecuritySettings()
    loadHealth()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAdmin])

  const handleCreateMcpToken = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setMcpNotice(null)
    const trimmed = mcpName.trim()
    if (!trimmed) {
      setMcpError(t('ies.mcp.name_required'))
      return
    }
    setMcpError(null)
    setMcpCreating(true)
    try {
      const expiresInDays = mcpExpiry === 'never' ? null : Number(mcpExpiry)
      const created = await createMcpToken({
        name: trimmed,
        expires_in_days: expiresInDays,
        allow_task_submission: mcpAllowSubmit,
      })
      setCreatedMcp(created)
      setCopiedField(null)
      setMcpName('')
      setMcpAllowSubmit(false)
      setMcpExpiry('90')
      setMcpTokens((prev) => [created.token, ...prev])
    } catch (err) {
      setMcpError(errorText(err))
    } finally {
      setMcpCreating(false)
    }
  }

  const handleRevokeMcpToken = async (token: McpToken) => {
    setMcpError(null)
    setMcpNotice(null)
    setMcpRevokingId(token.id)
    try {
      const updated = await revokeMcpToken(token.id)
      setMcpTokens((prev) => prev.map((item) => (item.id === updated.id ? updated : item)))
      if (createdMcp?.token.id === updated.id) {
        setCreatedMcp(null)
      }
      setMcpNotice(t('ies.mcp.revoked_notice', { name: token.name }))
    } catch (err) {
      setMcpError(errorText(err))
    } finally {
      setMcpRevokingId(null)
    }
  }

  const copyText = async (value: string, kind: 'token' | 'config') => {
    try {
      await navigator.clipboard.writeText(value)
      setCopiedField(kind)
    } catch {
      setCopiedField(null)
    }
  }

  const formatDate = (iso: string | null): string => {
    if (!iso) return ''
    return iso.slice(0, 16).replace('T', ' ')
  }

  /** 加载存储用量与健康状态(管理员)。 */
  const loadHealth = () => {
    setHealthBusy(true)
    setHealthError(null)
    Promise.all([getStorageStatus(), getAdminHealth()])
      .then(([storageData, healthData]) => {
        setStorage(storageData)
        setHealth(healthData)
      })
      .catch((err) => setHealthError(errorText(err)))
      .finally(() => setHealthBusy(false))
  }

  const handleChangePassword = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setNotice(null)
    if (!oldPassword || !newPassword || !confirmPassword) {
      setError(t('ies.auth.required'))
      return
    }
    if (newPassword !== confirmPassword) {
      setError(t('ies.auth.password_mismatch'))
      return
    }
    if (newPassword === oldPassword) {
      setError(t('ies.auth.same_password'))
      return
    }
    setError(null)
    setBusy(true)
    try {
      await changePassword({ old_password: oldPassword, new_password: newPassword })
      setNotice(t('ies.auth.password_changed'))
      setOldPassword('')
      setNewPassword('')
      setConfirmPassword('')
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const zh = locale === 'zh'

  return (
    <div className="ies-page ies-settings-page">
      <header className="ies-page-header">
        <div>
          <h1 className="ies-page-title">{t('ies.nav.settings')}</h1>
          {isAdmin === true ? <p className="ies-page-subtitle">{t('ies.admin.title')}</p> : null}
        </div>
      </header>

      {isAdmin === true ? (
        <div style={{ marginBottom: 'var(--ies-space-4)' }}>
          <Tabs<SettingsTab>
            activeId={activeTab}
            ariaLabel={t('ies.nav.settings')}
            onChange={setActiveTab}
            items={[
              { id: 'general', label: zh ? '常规与运维' : 'General & Ops' },
              { id: 'audit', label: t('ies.admin.audit') },
            ]}
          />
        </div>
      ) : null}

      {activeTab === 'audit' && isAdmin === true ? (
        <div className="ies-admin-page ies-stack">
          <AdminAuditPanel
            title={t('ies.admin.audit')}
            subtitle={
              zh
                ? '按时间倒序记录系统关键操作、操作者身份与请求追溯标识（只读）。'
                : 'Chronological read-only log of system actions, actors, and trace identifiers.'
            }
          />
        </div>
      ) : (
      <div className="ies-settings-grid">
        <div className="ies-settings-section-label">
          {zh ? '个人偏好与账户安全' : 'Preferences & Account Security'}
        </div>

        <Card className="ies-settings-card--wide">
          <div className="ies-settings-inline-row">
            <div>
              <strong style={{ fontSize: 'var(--ies-fs-md)' }}>{t('ies.nav.language')}</strong>
              <p className="ies-form-message" style={{ margin: '2px 0 0' }}>
                {zh ? '切换界面显示语言（与顶栏语言开关同步）。' : 'Switch interface display language (synced with top bar).'}
              </p>
            </div>
            <div
              className="ies-segmented"
              role="group"
              aria-label={t('ies.nav.language')}
            >
              <button
                type="button"
                className={`ies-segmented__btn${locale === 'zh' ? ' is-active' : ''}`}
                aria-pressed={locale === 'zh'}
                onClick={() => setLocale('zh')}
              >
                {t('ies.nav.lang_zh')}
              </button>
              <button
                type="button"
                className={`ies-segmented__btn${locale === 'en' ? ' is-active' : ''}`}
                aria-pressed={locale === 'en'}
                onClick={() => setLocale('en')}
              >
                {t('ies.nav.lang_en')}
              </button>
            </div>
          </div>
        </Card>

        <Card title={t('ies.auth.change_password')} className="ies-settings-card--wide">
          <form onSubmit={handleChangePassword} noValidate>
            <div className="ies-form-grid">
              <FormField label={t('ies.auth.old_password')} htmlFor="settings-old-password" required>
                <Input
                  id="settings-old-password"
                  name="old_password"
                  type="password"
                  value={oldPassword}
                  onChange={(event) => setOldPassword(event.target.value)}
                  autoComplete="current-password"
                  disabled={busy}
                />
              </FormField>
              <FormField label={t('ies.auth.new_password')} htmlFor="settings-new-password" required>
                <Input
                  id="settings-new-password"
                  name="new_password"
                  type="password"
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                  autoComplete="new-password"
                  disabled={busy}
                />
              </FormField>
              <FormField label={t('ies.auth.confirm_password')} htmlFor="settings-confirm-password" required>
                <Input
                  id="settings-confirm-password"
                  name="confirm_password"
                  type="password"
                  value={confirmPassword}
                  onChange={(event) => setConfirmPassword(event.target.value)}
                  autoComplete="new-password"
                  disabled={busy}
                />
              </FormField>
            </div>
            {error ? (
              <Alert variant="error" title={error} closable onClose={() => setError(null)} />
            ) : null}
            {notice ? (
              <Alert variant="success" closable onClose={() => setNotice(null)}>
                {notice}
              </Alert>
            ) : null}
            <div className="ies-settings__actions">
              <Button type="submit" variant="secondary" loading={busy}>
                {t('ies.auth.change_password')}
              </Button>
            </div>
          </form>
        </Card>

        <div className="ies-settings-section-label">
          {zh ? '开发者与 AI 协同' : 'Developer & AI Integration'}
        </div>

        <Card
          title={t('ies.mcp.title')}
          className="ies-settings-card--wide"
          actions={mcpLoading ? <Badge label={t('ies.common.loading')} variant="neutral" /> : undefined}
        >
          <p className="ies-form-message">{t('ies.mcp.subtitle')}</p>
          <div className="ies-mcp-banner">
            <div className="ies-mcp-item__meta">
              <strong>{t('ies.mcp.skill_title')}</strong>
              <span className="ies-form-message">{t('ies.mcp.skill_desc')}</span>
            </div>
            <a
              href="/skills/pies-mcp-workflow.zip"
              download="pies-mcp-workflow.zip"
              className="ies-btn ies-btn--secondary ies-btn--sm"
              data-testid="mcp-skill-download"
            >
              {t('ies.mcp.skill_download')}
            </a>
          </div>
          <form onSubmit={handleCreateMcpToken} noValidate className="ies-subblock">
            <div className="ies-mcp-form-row">
              <FormField label={t('ies.mcp.name_label')} htmlFor="mcp-token-name" required>
                <Input
                  id="mcp-token-name"
                  name="mcp_token_name"
                  value={mcpName}
                  placeholder={t('ies.mcp.name_placeholder')}
                  onChange={(event) => setMcpName(event.target.value)}
                  disabled={mcpCreating}
                />
              </FormField>
              <FormField label={t('ies.mcp.expiry_label')} htmlFor="mcp-token-expiry">
                <Select
                  id="mcp-token-expiry"
                  value={mcpExpiry}
                  onChange={(event) => setMcpExpiry(event.target.value as '30' | '90' | 'never')}
                  disabled={mcpCreating}
                >
                  <option value="30">{t('ies.mcp.expiry_30d')}</option>
                  <option value="90">{t('ies.mcp.expiry_90d')}</option>
                  <option value="never">{t('ies.mcp.expiry_never')}</option>
                </Select>
              </FormField>
            </div>

            <div className="ies-mt-2">
              <Checkbox
                id="mcp-token-allow-submit"
                checked={mcpAllowSubmit}
                disabled={mcpCreating}
                onChange={(event) => setMcpAllowSubmit(event.target.checked)}
                label={t('ies.mcp.allow_submit_label')}
              />
            </div>
            <p className="ies-form-message ies-mt-2">
              {t('ies.mcp.allow_submit_hint')}
            </p>

            {mcpError ? (
              <div className="ies-mt-2">
                <Alert variant="error" title={mcpError} closable onClose={() => setMcpError(null)} />
              </div>
            ) : null}
            {mcpNotice ? (
              <div className="ies-mt-2">
                <Alert variant="success" closable onClose={() => setMcpNotice(null)}>
                  {mcpNotice}
                </Alert>
              </div>
            ) : null}

            <div className="ies-settings__actions">
              <Button type="submit" variant="primary" loading={mcpCreating}>
                {t('ies.mcp.create_submit')}
              </Button>
            </div>
          </form>

          {createdMcp ? (
            <div className="ies-mcp-reveal" role="region" aria-label={t('ies.mcp.plaintext_label')}>
              <Alert variant="warning" closable onClose={() => setCreatedMcp(null)}>
                {t('ies.mcp.created_warning')}
              </Alert>
              <div className="ies-mt-3">
                <div className="ies-mcp-item__head">
                  <strong>{t('ies.mcp.plaintext_label')}</strong>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => void copyText(createdMcp.plaintext_token, 'token')}
                  >
                    {copiedField === 'token' ? t('ies.common.copied') : t('ies.mcp.copy_token')}
                  </Button>
                </div>
                <code className="ies-mcp-code" data-testid="mcp-plaintext-token">
                  {createdMcp.plaintext_token}
                </code>
              </div>

              <div className="ies-mt-3">
                <div className="ies-mcp-item__head">
                  <strong>{t('ies.mcp.config_snippet_label')}</strong>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() =>
                      void copyText(
                        buildMcpClientConfigJson(window.location.origin, createdMcp.plaintext_token),
                        'config',
                      )
                    }
                  >
                    {copiedField === 'config' ? t('ies.common.copied') : t('ies.mcp.copy_config')}
                  </Button>
                </div>
                <pre className="ies-mcp-code" data-testid="mcp-config-snippet">
                  {buildMcpClientConfigJson(window.location.origin, createdMcp.plaintext_token)}
                </pre>
              </div>
            </div>
          ) : null}

          <div className="ies-mcp-list">
            {mcpTokens.length === 0 && !mcpLoading ? (
              <p className="ies-form-message">{t('ies.mcp.empty')}</p>
            ) : (
              mcpTokens.map((item) => (
                <div key={item.id} className="ies-mcp-item">
                  <div className="ies-mcp-item__meta">
                    <div className="ies-mcp-item__head">
                      <strong>{item.name}</strong>
                      <code className="ies-mono">{item.token_prefix}…</code>
                      <Badge
                        label={t(`ies.mcp.status_${item.status}`)}
                        variant={
                          item.status === 'active'
                            ? 'success'
                            : item.status === 'expired'
                              ? 'warning'
                              : 'neutral'
                        }
                      />
                      <Badge
                        label={
                          item.allow_task_submission
                            ? t('ies.mcp.scope_compute')
                            : t('ies.mcp.scope_draft_only')
                        }
                        variant={item.allow_task_submission ? 'info' : 'neutral'}
                      />
                    </div>
                    <span className="ies-form-message ies-mono">
                      {t('ies.mcp.created_at', { date: formatDate(item.created_at) })} ·{' '}
                      {item.expires_at
                        ? t('ies.mcp.expires_at', { date: formatDate(item.expires_at) })
                        : t('ies.mcp.expires_never_badge')}
                    </span>
                  </div>
                  {item.status === 'active' ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="danger-outline"
                      loading={mcpRevokingId === item.id}
                      onClick={() => void handleRevokeMcpToken(item)}
                    >
                      {t('ies.mcp.revoke')}
                    </Button>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </Card>

        {isAdmin === true ? (
          <>
            <div className="ies-settings-section-label">
              {zh ? '系统运维与安全' : 'System Administration'}
            </div>

            <Card title={t('ies.admin.security')}>
              {securityError ? (
                <Alert variant="error" title={securityError} closable onClose={() => setSecurityError(null)} />
              ) : null}
              {registrationEnabled === null ? (
                <p className="ies-text-secondary">{t('ies.common.loading')}</p>
              ) : (
                <Checkbox
                  id="settings-registration"
                  checked={registrationEnabled}
                  disabled={securityBusy}
                  onChange={(event) => handleToggleRegistration(event.target.checked)}
                  label={t('ies.admin.open_registration')}
                />
              )}
              <p className="ies-form-message ies-mt-2">{t('ies.admin.registration_hint')}</p>
            </Card>

            <div className="ies-settings-card-wrap">
              <Card title={t('ies.admin.health')} actions={healthBusy ? <Badge label={t('ies.common.loading')} variant="neutral" /> : undefined}>
              {healthError ? (
                <Alert variant="error" title={healthError} closable onClose={() => setHealthError(null)}>
                  <Button variant="secondary" size="sm" onClick={() => void loadHealth()}>
                    {t('ies.common.retry')}
                  </Button>
                </Alert>
              ) : storage === null || health === null ? (
                <p className="ies-text-secondary">{t('ies.common.loading')}</p>
              ) : (
                <>
                  <dl className="ies-health-strip">
                    <div className="ies-kv-grid__item">
                      <dt>{zh ? '运行状态' : 'Status'}</dt>
                      <dd>
                        <Badge
                          label={t(`ies.admin.health_${health.status ?? 'down'}`)}
                          variant={health.status === 'ok' ? 'success' : health.status === 'degraded' ? 'warning' : 'danger'}
                          icon={health.status === 'ok' ? 'check' : 'warning'}
                        />
                      </dd>
                    </div>
                    <div className="ies-kv-grid__item">
                      <dt>{t('ies.admin.storage_used')}</dt>
                      <dd className="ies-mono">{formatBytes(storage.total_bytes)}</dd>
                    </div>
                    <div className="ies-kv-grid__item">
                      <dt>{t('ies.admin.object_count')}</dt>
                      <dd className="ies-mono">{storage.object_count}</dd>
                    </div>
                    <div className="ies-kv-grid__item">
                      <dt>{t('ies.admin.version')}</dt>
                      <dd className="ies-mono">v{health.version}</dd>
                    </div>
                  </dl>
                  {health.status === 'degraded' ? (
                    <p className="ies-form-message ies-mt-2">
                      {t('ies.admin.health_degraded_hint')}
                    </p>
                  ) : null}
                  <p className="ies-form-message ies-mt-2">
                    {t('ies.admin.health_hint')}
                  </p>
                </>
              )}
              </Card>
            </div>

            <div className="ies-settings-section-label">
              {zh ? '系统版本与更新' : 'System Version & Updates'}
            </div>
            <SystemUpdatePanel />
          </>
        ) : null}

        <div className="ies-settings-section-label">
          {zh ? '关于与版权声明' : 'About & Legal'}
        </div>

        <Card title={zh ? '关于 pIES' : 'About pIES'} className="ies-settings-card--wide">
          <div className="ies-about-header">
            <a
              href={zh ? 'https://pies.maopao.fun/zh/' : 'https://pies.maopao.fun/en/'}
              target="_blank"
              rel="noopener noreferrer"
              className="ies-about-brand"
              aria-label={t('ies.about.official_website_aria')}
            >
              <BrandMark className="ies-about-brand__mark" title="pIES" />
              <div className="ies-about-brand__meta">
                <div className="ies-about-brand__title">
                  <span>pIES</span>
                  {serviceVersion || health?.version ? (
                    <Badge
                      label={`v${serviceVersion ?? health?.version}`}
                      variant="neutral"
                      size="sm"
                    />
                  ) : null}
                </div>
                <p className="ies-about-brand__desc">
                  {zh
                    ? '开源综合能源系统规划与经济测算工作台'
                    : 'Open-Source Integrated Energy System Planning & Financial Workbench'}
                </p>
              </div>
            </a>
          </div>

          <dl className="ies-kv-grid ies-mt-3">
            <div className="ies-kv-grid__item">
              <dt>{zh ? '当前版本' : 'Version'}</dt>
              <dd className="ies-mono">
                {serviceVersion || health?.version ? `v${serviceVersion ?? health?.version}` : '—'}
              </dd>
            </div>
            <div className="ies-kv-grid__item">
              <dt>{zh ? '开源许可证' : 'Open-Source License'}</dt>
              <dd className="ies-mono">MPL-2.0</dd>
            </div>
            <div className="ies-kv-grid__item">
              <dt>{zh ? '版权声明' : 'Copyright'}</dt>
              <dd>Copyright © 2026 pIES Contributors</dd>
            </div>
            <div className="ies-kv-grid__item">
              <dt>{zh ? '官方网站' : 'Official Website'}</dt>
              <dd>
                <a
                  href={zh ? 'https://pies.maopao.fun/zh/' : 'https://pies.maopao.fun/en/'}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ies-about-link"
                >
                  https://pies.maopao.fun
                </a>
              </dd>
            </div>
            <div className="ies-kv-grid__item">
              <dt>{zh ? '官方源码' : 'Official Source'}</dt>
              <dd>
                <a
                  href="https://github.com/ThermalEng/pIES"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ies-about-link"
                >
                  github.com/ThermalEng/pIES
                </a>
              </dd>
            </div>
            <div className="ies-kv-grid__item">
              <dt>{zh ? '联系邮箱' : 'Contact Email'}</dt>
              <dd>
                <a href="mailto:pies@team.maopao.fun" className="ies-about-link ies-mono">
                  pies@team.maopao.fun
                </a>
              </dd>
            </div>
          </dl>

          <div className="ies-about-links">
            <a
              href="https://github.com/ThermalEng/pIES/blob/master/LICENSE"
              target="_blank"
              rel="noopener noreferrer"
              className="ies-btn ies-btn--secondary ies-btn--sm"
            >
              {zh ? 'MPL-2.0 许可证' : 'MPL-2.0 License'}
            </a>
            <a
              href="https://github.com/ThermalEng/pIES/blob/master/NOTICE"
              target="_blank"
              rel="noopener noreferrer"
              className="ies-btn ies-btn--secondary ies-btn--sm"
            >
              {zh ? '版权与来源声明 (NOTICE)' : 'Copyright Notice (NOTICE)'}
            </a>
            <a
              href={zh ? 'https://pies.maopao.fun/zh/reference/trademarks' : 'https://pies.maopao.fun/en/reference/trademarks'}
              target="_blank"
              rel="noopener noreferrer"
              className="ies-btn ies-btn--secondary ies-btn--sm"
            >
              {zh ? '商标与品牌使用政策' : 'Trademark & Brand Policy'}
            </a>
          </div>

          <p className="ies-form-message ies-mt-3">
            {zh
              ? '本软件遵循 Mozilla Public License 2.0 (MPL-2.0) 开源发布，允许自由使用、修改与商业集成。pIES 名称及官方 Logo 的商标权不随软件开源授权自动授予，详见商标与品牌使用政策。'
              : 'Released under the Mozilla Public License 2.0 (MPL-2.0), permitting free use, modification, and commercial integration. Trademark rights in the pIES name and official logos are not granted automatically by the open-source license; see the Trademark & Brand Policy.'}
          </p>
        </Card>
      </div>
      )}
    </div>
  )
}
