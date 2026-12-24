/**
 * 系统版本检测与一键自动升级面板（设置页管理员专属，锚点 #system-update）。
 */

import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'

import { Alert, Badge, Button, Card, FormField, Select } from '../../components/ui'
import { errorMessage, useI18n } from '../../i18n'
import {
  getSystemUpdateStatus,
  getSystemUpgradeStatus,
  triggerSystemUpgrade,
} from './api'
import type {
  SystemUpdateStatusDto,
  SystemUpgradeJobDto,
  SystemUpgradePhase,
} from './contracts'

const ACTIVE_PHASES = new Set<SystemUpgradePhase>([
  'pulling',
  'backing_up',
  'switching',
  'verifying',
])

const PHASE_STEPS: Array<{ key: SystemUpgradePhase; zh: string; en: string }> = [
  { key: 'pulling', zh: '1. 预拉取镜像', en: '1. Pull Images' },
  { key: 'backing_up', zh: '2. 停写一致性备份', en: '2. Backup' },
  { key: 'switching', zh: '3. 切换容器栈', en: '3. Switch Stack' },
  { key: 'verifying', zh: '4. 就绪验收', en: '4. Verify Ready' },
]

function phaseIndex(phase: SystemUpgradePhase): number {
  const idx = PHASE_STEPS.findIndex((s) => s.key === phase)
  return idx >= 0 ? idx : -1
}

export function SystemUpdatePanel() {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const location = useLocation()
  const sectionRef = useRef<HTMLDivElement | null>(null)

  const [status, setStatus] = useState<SystemUpdateStatusDto | null>(null)
  const [selectedPrefix, setSelectedPrefix] = useState<string>('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [confirmOpen, setConfirmOpen] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [job, setJob] = useState<SystemUpgradeJobDto | null>(null)
  const [reconnecting, setReconnecting] = useState(false)

  const loadStatus = async (opts?: { forceRefresh?: boolean; imagePrefix?: string }) => {
    setLoading(true)
    setError(null)
    try {
      const data = await getSystemUpdateStatus(opts)
      setStatus(data)
      setSelectedPrefix(data.image_prefix)
      if (data.upgrade_job && data.upgrade_job.status !== 'idle') {
        setJob(data.upgrade_job)
      }
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void loadStatus()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (location.hash === '#system-update' && sectionRef.current) {
      sectionRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [location.hash, status])

  const isUpgrading = job !== null && ACTIVE_PHASES.has(job.status)

  useEffect(() => {
    if (!isUpgrading) return
    let cancelled = false
    const timer = window.setInterval(async () => {
      try {
        const nextJob = await getSystemUpgradeStatus()
        if (cancelled) return
        setReconnecting(false)
        setJob(nextJob)
        if (!ACTIVE_PHASES.has(nextJob.status)) {
          void loadStatus({ forceRefresh: false, imagePrefix: selectedPrefix || undefined })
        }
      } catch {
        // 容器切换重启窗口（约 15–30s）出现 502 / 网络中断属预期现象，持续重连轮询
        if (!cancelled) setReconnecting(true)
      }
    }, 3000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isUpgrading, selectedPrefix])

  const handleRegistryChange = (nextPrefix: string) => {
    setSelectedPrefix(nextPrefix)
    setConfirmOpen(false)
    void loadStatus({ forceRefresh: true, imagePrefix: nextPrefix })
  }

  const handleStartUpgrade = async () => {
    if (!status) return
    const targetTag = status.latest_tag || 'latest'
    const preset = status.available_registries.find((r) => r.image_prefix === selectedPrefix)
    setSubmitting(true)
    setError(null)
    try {
      const started = await triggerSystemUpgrade({
        target_tag: targetTag,
        image_prefix: selectedPrefix || status.image_prefix,
        infra_prefix: preset ? preset.infra_prefix : status.infra_prefix,
      })
      setJob(started)
      setConfirmOpen(false)
      setReconnecting(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }

  const currentPhaseIdx = job ? phaseIndex(job.status) : -1
  const registryOptions = status
    ? [
        ...status.available_registries.map((r) => ({
          value: r.image_prefix,
          label: zh ? r.label_zh : r.label_en,
        })),
        ...(status.available_registries.some((r) => r.image_prefix === status.image_prefix)
          ? []
          : [
              {
                value: status.image_prefix,
                label: zh
                  ? `自定义镜像源（${status.image_prefix}）`
                  : `Custom Registry (${status.image_prefix})`,
              },
            ]),
      ]
    : []

  const statusBadge = (() => {
    if (!status) return null
    if (!status.registry_reachable) {
      return (
        <Badge
          label={zh ? '离线 / 暂不可达' : 'Registry Unreachable'}
          variant="neutral"
          size="sm"
        />
      )
    }
    if (status.update_available && status.latest_tag) {
      return (
        <Badge
          label={zh ? `发现新版本 ${status.latest_tag}` : `Update Available ${status.latest_tag}`}
          variant="warning"
          size="sm"
        />
      )
    }
    return <Badge label={zh ? '已是最新版本' : 'Up to Date'} variant="success" size="sm" />
  })()

  return (
    <div id="system-update" ref={sectionRef} className="ies-settings-card--wide">
      <Card
        title={zh ? '系统版本与更新' : 'System Version & Updates'}
        actions={
          <div className="ies-inline-actions">
            {statusBadge}
            <Button
              variant="secondary"
              size="sm"
              loading={loading}
              disabled={isUpgrading}
              onClick={() =>
                void loadStatus({
                  forceRefresh: true,
                  imagePrefix: selectedPrefix || undefined,
                })
              }
            >
              {zh ? '检查更新' : 'Check for Updates'}
            </Button>
          </div>
        }
      >
        {error !== null ? <Alert variant="error">{error}</Alert> : null}

        {status !== null ? (
          <>
            <dl className="ies-kv-grid">
              <div className="ies-kv-grid__item">
                <dt>{zh ? '当前运行版本' : 'Current Version'}</dt>
                <dd className="ies-mono">v{status.current_version}</dd>
              </div>
              <div className="ies-kv-grid__item">
                <dt>{zh ? '仓库最新版本' : 'Latest Available'}</dt>
                <dd className="ies-mono">
                  {status.registry_reachable && status.latest_tag
                    ? status.latest_tag
                    : zh
                      ? '暂不可达'
                      : 'Unavailable'}
                </dd>
              </div>
              <div className="ies-kv-grid__item">
                <dt>{zh ? '部署模式' : 'Deployment Mode'}</dt>
                <dd>
                  {status.deployment_mode === 'image'
                    ? zh
                      ? '预构建 Docker 镜像'
                      : 'Prebuilt Docker Images'
                    : zh
                      ? '源码开发构建'
                      : 'Source Build'}
                </dd>
              </div>
              <div className="ies-kv-grid__item">
                <dt>{zh ? '进行中计算任务' : 'Active Tasks'}</dt>
                <dd className="ies-mono">{status.active_tasks_count}</dd>
              </div>
              {status.release_created_at ? (
                <div className="ies-kv-grid__item">
                  <dt>{zh ? '新版构建时间' : 'Release Built At'}</dt>
                  <dd className="ies-mono">{status.release_created_at}</dd>
                </div>
              ) : null}
              <div className="ies-kv-grid__item">
                <dt>{zh ? '更新日志' : 'Release Notes'}</dt>
                <dd>
                  <a
                    href={status.changelog_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="ies-about-link"
                  >
                    {zh ? '查看发布说明' : 'View Release Notes'}
                  </a>
                </dd>
              </div>
            </dl>

            <div className="ies-mt-3">
              <FormField
                htmlFor="pies-registry-select"
                label={zh ? '镜像分发仓库' : 'Image Registry Source'}
                hint={
                  zh
                    ? '检测更新与一键升级将直连所选仓库；国内推荐腾讯云 TCR（阿里云 ACR 备用），国际推荐 GHCR。'
                    : 'Update checks and one-click upgrades pull directly from the selected registry.'
                }
              >
                <Select
                  id="pies-registry-select"
                  value={selectedPrefix}
                  disabled={loading || isUpgrading}
                  onChange={(e) => handleRegistryChange(e.target.value)}
                >
                  {registryOptions.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </Select>
              </FormField>
            </div>

            {!status.registry_reachable ? (
              <div className="ies-mt-3">
                <Alert variant="info">
                  {zh
                    ? '当前无法连接所选镜像仓库（可能处于离线/内网环境），不影响本地建模与计算功能；可切换备用镜像源或稍后手动刷新。'
                    : 'Unable to reach the selected registry (offline or restricted network). Local modeling and computation remain unaffected.'}
                </Alert>
              </div>
            ) : null}

            {status.update_available && !status.compose_schema_compatible ? (
              <div className="ies-mt-3">
                <Alert
                  variant="warning"
                  title={zh ? '需要手动更新编排文件' : 'Manual Compose Update Required'}
                >
                  {zh
                    ? `目标版本要求 Compose 编排版本 ${status.target_compose_schema}（当前本地为 ${status.local_compose_schema}）。为保护本地自定义配置，应用内升级不会覆盖 docker-compose.yml，请按部署手册在终端更新后升级。`
                    : `Target release requires Compose schema v${status.target_compose_schema} (local is v${status.local_compose_schema}). Please update docker-compose.yml manually before upgrading.`}
                </Alert>
              </div>
            ) : null}

            {status.update_available && !status.min_upgrade_satisfied && status.min_upgrade_from ? (
              <div className="ies-mt-3">
                <Alert
                  variant="warning"
                  title={zh ? '不支持跨版本直接跳级' : 'Intermediate Upgrade Required'}
                >
                  {zh
                    ? `当前版本 (v${status.current_version}) 低于目标版本要求的最低前置版本 (v${status.min_upgrade_from})，请先在终端通过 pies-ops 升级至 v${status.min_upgrade_from} 后再继续。`
                    : `Current version (v${status.current_version}) is below the minimum prerequisite (v${status.min_upgrade_from}). Please upgrade to v${status.min_upgrade_from} first.`}
                </Alert>
              </div>
            ) : null}

            {status.update_available && status.active_tasks_count > 0 ? (
              <div className="ies-mt-3">
                <Alert variant="warning">
                  {zh
                    ? `当前有 ${status.active_tasks_count} 个排队或运行中的计算任务，为避免中断在途求解，请等待全部任务完成后再执行一键升级。`
                    : `${status.active_tasks_count} active calculation task(s) are running or queued. Wait for completion before upgrading.`}
                </Alert>
              </div>
            ) : null}

            {status.deployment_mode !== 'image' || !status.auto_upgrade_enabled ? (
              <p className="ies-form-message ies-mt-3">
                {zh
                  ? '当前为源码开发部署或未开启 PIES_AUTO_UPGRADE_ENABLED=true，应用内一键升级已禁用；如需升级请在终端运行 bash scripts/pies-ops.sh upgrade。'
                  : 'In-app auto-upgrade is disabled in source-build mode or when PIES_AUTO_UPGRADE_ENABLED is false. Use scripts/pies-ops.sh upgrade from your terminal.'}
              </p>
            ) : null}

            {status.update_available && status.can_auto_upgrade && !isUpgrading ? (
              <div className="ies-mt-3">
                {!confirmOpen ? (
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => setConfirmOpen(true)}
                  >
                    {zh
                      ? `一键升级到 ${status.latest_tag}`
                      : `Upgrade to ${status.latest_tag}`}
                  </Button>
                ) : (
                  <Alert
                    variant="warning"
                    title={
                      zh
                        ? `确认升级到 ${status.latest_tag}？`
                        : `Confirm upgrade to ${status.latest_tag}?`
                    }
                  >
                    <p>
                      {zh
                        ? '升级将先在线预拉取新镜像，随后自动创建数据库与对象一致性备份快照并重启服务（约中断 15–30 秒）。若新版本就绪校验失败，将自动回滚至当前版本与备份快照。'
                        : 'The updater will pre-pull new images, create a consistent backup snapshot, and restart services (~15–30s downtime). Any readiness failure triggers automatic rollback.'}
                    </p>
                    <div className="ies-inline-actions ies-mt-2">
                      <Button
                        variant="primary"
                        size="sm"
                        loading={submitting}
                        onClick={() => void handleStartUpgrade()}
                      >
                        {zh ? '确认开始升级' : 'Confirm Upgrade'}
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={submitting}
                        onClick={() => setConfirmOpen(false)}
                      >
                        {zh ? '取消' : 'Cancel'}
                      </Button>
                    </div>
                  </Alert>
                )}
              </div>
            ) : null}
          </>
        ) : loading ? (
          <p className="ies-form-message">{zh ? '正在检测系统版本...' : 'Checking system version...'}</p>
        ) : null}

        {job !== null && job.status !== 'idle' ? (
          <div className="ies-mt-3">
            {isUpgrading ? (
              <Alert
                variant="info"
                title={
                  reconnecting
                    ? zh
                      ? '正在切换容器并重启服务，自动重连中...'
                      : 'Switching containers and restarting services, reconnecting...'
                    : zh
                      ? `正在自动升级至 ${job.pinned_tag || job.target_tag || ''}...`
                      : `Upgrading to ${job.pinned_tag || job.target_tag || ''}...`
                }
              >
                <div className="ies-update-steps">
                  {PHASE_STEPS.map((step, idx) => {
                    const done = currentPhaseIdx > idx
                    const active = currentPhaseIdx === idx
                    return (
                      <span
                        key={step.key}
                        className={`ies-update-step${done ? ' ies-update-step--done' : active ? ' ies-update-step--active' : ''}`}
                      >
                        {zh ? step.zh : step.en}
                      </span>
                    )
                  })}
                </div>
              </Alert>
            ) : job.status === 'succeeded' ? (
              <Alert
                variant="success"
                title={
                  zh
                    ? `系统已成功升级至 ${job.pinned_tag || job.target_tag || ''}`
                    : `Successfully upgraded to ${job.pinned_tag || job.target_tag || ''}`
                }
              >
                {job.backup_path ? (
                  <p className="ies-mono">
                    {zh ? '升级前备份归档：' : 'Pre-upgrade backup: '}
                    {job.backup_path}
                  </p>
                ) : null}
                <div className="ies-mt-2">
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => window.location.reload()}
                  >
                    {zh ? '立即刷新页面加载新版本' : 'Reload Page'}
                  </Button>
                </div>
              </Alert>
            ) : (
              <Alert
                variant="error"
                title={
                  job.status === 'rolled_back'
                    ? zh
                      ? '升级失败，已自动回滚至升级前版本'
                      : 'Upgrade failed; automatically rolled back'
                    : zh
                      ? '系统升级失败'
                      : 'System upgrade failed'
                }
              >
                {job.error ? <p>{job.error}</p> : null}
                {job.backup_path ? (
                  <p className="ies-mono">
                    {zh ? '保留备份归档：' : 'Backup archive: '}
                    {job.backup_path}
                  </p>
                ) : null}
              </Alert>
            )}

            {job.logs && job.logs.length > 0 ? (
              <pre className="ies-update-logs ies-mt-2">{job.logs.slice(-15).join('\n')}</pre>
            ) : null}
          </div>
        ) : null}
      </Card>
    </div>
  )
}
