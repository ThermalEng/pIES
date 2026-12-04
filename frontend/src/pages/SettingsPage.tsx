/**
 * 系统设置页(/settings,默认导出 SettingsPage)。
 *
 * 当前能力(均复用既有 API 与消息键):
 *   - 语言偏好:切换 zh/en,持久化到 localStorage,与全局 I18nProvider 联动;
 *   - 修改密码:调用 POST /api/auth/change-password。后端在改密后轮换凭证版本,
 *     当前会话随即失效——下一次请求由全局 401 处理器(api/client + App)引导重新登录,
 *     因此成功后仅提示(ies.auth.password_changed)并清空表单;
 *   - 安全设置(仅管理员): 自助注册开关
 *   - 服务健康(仅管理员):存储用量/对象数 + 健康状态
 *     (QA-E2E-01 场景 7: 管理员查看存储健康)。
 *   账号管理(用户列表/停用/重置密码/删除)已移至一级入口 /admin/users。
 */

import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { useOutletContext } from 'react-router-dom'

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
  getStorageStatus,
  setRegistrationEnabled,
} from '../features/admin'
import type { StorageStatus } from '../features/admin'
import { errorMessage, useI18n } from '../i18n'
import { Alert, Badge, Button, Card, FormField, Input } from '../components/ui'
import { formatBytes } from '../lib/format'
import type { HealthStatus } from '../types'

export default function SettingsPage() {
  const { t, locale, setLocale } = useI18n()
  const { isAdmin } = useOutletContext<{ isAdmin: boolean | null }>() as { isAdmin: boolean | null }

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

  return (
    <div className="ies-page">
      <header className="ies-page-header">
        <h1 className="ies-page-title">{t('ies.nav.settings')}</h1>
        {isAdmin === true ? <p className="ies-page-subtitle">{t('ies.admin.title')}</p> : null}
      </header>

      <div className="ies-settings-grid">
        <Card title={t('ies.nav.language')}>
          <div
            className="ies-settings__lang"
            role="group"
            aria-label={t('ies.nav.language')}
          >
            <Button
              type="button"
              variant={locale === 'zh' ? 'primary' : 'secondary'}
              aria-pressed={locale === 'zh'}
              onClick={() => setLocale('zh')}
            >
              {t('ies.nav.lang_zh')}
            </Button>
            <Button
              type="button"
              variant={locale === 'en' ? 'primary' : 'secondary'}
              aria-pressed={locale === 'en'}
              onClick={() => setLocale('en')}
            >
              {t('ies.nav.lang_en')}
            </Button>
          </div>
        </Card>

        <Card title={t('ies.auth.change_password')}>
          <form onSubmit={handleChangePassword} noValidate>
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
            {error ? (
              <Alert variant="error" title={error} closable onClose={() => setError(null)} />
            ) : null}
            {notice ? (
              <Alert variant="success" closable onClose={() => setNotice(null)}>
                {notice}
              </Alert>
            ) : null}
            <div className="ies-settings__actions">
              <Button type="submit" variant="primary" loading={busy}>
                {t('ies.auth.change_password')}
              </Button>
            </div>
          </form>
        </Card>

        <Card
          title={t('ies.mcp.title')}
          className="ies-settings-card--wide"
          actions={mcpLoading ? <Badge label={t('ies.common.loading')} variant="neutral" /> : undefined}
        >
          <p className="ies-form-message">{t('ies.mcp.subtitle')}</p>
          <div className="ies-mcp-item" style={{ marginTop: 'var(--ies-space-3)' }}>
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
          <form onSubmit={handleCreateMcpToken} noValidate style={{ marginTop: 'var(--ies-space-3)' }}>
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
                <select
                  id="mcp-token-expiry"
                  className="ies-input"
                  value={mcpExpiry}
                  onChange={(event) => setMcpExpiry(event.target.value as '30' | '90' | 'never')}
                  disabled={mcpCreating}
                >
                  <option value="30">{t('ies.mcp.expiry_30d')}</option>
                  <option value="90">{t('ies.mcp.expiry_90d')}</option>
                  <option value="never">{t('ies.mcp.expiry_never')}</option>
                </select>
              </FormField>
            </div>

            <div className="ies-settings__toggle-row" style={{ marginTop: 'var(--ies-space-2)' }}>
              <input
                id="mcp-token-allow-submit"
                type="checkbox"
                checked={mcpAllowSubmit}
                disabled={mcpCreating}
                onChange={(event) => setMcpAllowSubmit(event.target.checked)}
              />
              <label className="ies-checkbox-label" htmlFor="mcp-token-allow-submit">
                {t('ies.mcp.allow_submit_label')}
              </label>
            </div>
            <p className="ies-form-message" style={{ marginTop: 'var(--ies-space-1)' }}>
              {t('ies.mcp.allow_submit_hint')}
            </p>

            {mcpError ? (
              <Alert variant="error" title={mcpError} closable onClose={() => setMcpError(null)} />
            ) : null}
            {mcpNotice ? (
              <Alert variant="success" closable onClose={() => setMcpNotice(null)}>
                {mcpNotice}
              </Alert>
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
              <div style={{ marginTop: 'var(--ies-space-3)' }}>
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

              <div style={{ marginTop: 'var(--ies-space-3)' }}>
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
                      <code>{item.token_prefix}…</code>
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
                    <span className="ies-form-message">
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
                      variant="danger"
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
            <Card title={t('ies.admin.security')}>
          {securityError ? (
            <Alert variant="error" title={securityError} closable onClose={() => setSecurityError(null)} />
          ) : null}
          {registrationEnabled === null ? (
            <p>{t('ies.common.loading')}</p>
          ) : (
            <div className="ies-settings__toggle-row">
              <label className="ies-checkbox-label" htmlFor="settings-registration">
                {t('ies.admin.open_registration')}
              </label>
              <input
                id="settings-registration"
                type="checkbox"
                checked={registrationEnabled}
                disabled={securityBusy}
                onChange={(event) => handleToggleRegistration(event.target.checked)}
              />
            </div>
          )}
          <p className="ies-form-message">{t('ies.admin.registration_hint')}</p>
        </Card>

        <Card title={t('ies.admin.health')} actions={healthBusy ? <Badge label={t('ies.common.loading')} variant="neutral" /> : undefined}>
          {healthError ? (
            <Alert variant="error" title={healthError} closable onClose={() => setHealthError(null)}>
              <Button variant="secondary" size="sm" onClick={() => void loadHealth()}>
                {t('ies.common.retry')}
              </Button>
            </Alert>
          ) : storage === null || health === null ? (
            <p>{t('ies.common.loading')}</p>
          ) : (
            <>
              <div className="ies-meta-grid">
                <div>
                  <h4 className="ies-config-section-title">{t('ies.admin.storage')}</h4>
                  <div className="ies-flex" style={{ flexWrap: 'wrap', gap: 'var(--ies-space-2)' }}>
                    <span className="ies-form-message">
                      {t('ies.admin.storage_used')}: {formatBytes(storage.total_bytes)}
                    </span>
                    <span className="ies-form-message">
                      {t('ies.admin.object_count')}: {storage.object_count}
                    </span>
                  </div>
                </div>
                <div>
                  <h4 className="ies-config-section-title">{t('ies.admin.health')}</h4>
                  <div className="ies-flex" style={{ flexWrap: 'wrap', gap: 'var(--ies-space-2)' }}>
                    <Badge
                      label={t(`ies.admin.health_${health.status ?? 'down'}`)}
                      variant={health.status === 'ok' ? 'success' : health.status === 'degraded' ? 'warning' : 'danger'}
                      icon={health.status === 'ok' ? 'check' : 'warning'}
                    />
                  </div>
                  {health.status === 'degraded' ? (
                    <p className="ies-form-message" style={{ marginTop: 'var(--ies-space-1)' }}>
                      {t('ies.admin.health_degraded_hint')}
                    </p>
                  ) : null}
                  <p className="ies-form-message" style={{ marginTop: 'var(--ies-space-1)' }}>
                    {t('ies.admin.health_hint')}
                  </p>
                </div>
              </div>
              <div style={{ marginTop: 'var(--ies-space-3)', borderTop: '1px solid var(--ies-color-border)', paddingTop: 'var(--ies-space-2)' }}>
                <span className="ies-form-message">
                  {t('ies.admin.version')}: v{health.version}
                </span>
              </div>
            </>
          )}
        </Card>
          </>
        ) : null}
      </div>
    </div>
  )
}
