/**
 * 项目插件实例兼容性检查与升级对话框。
 *
 * 支持两种模式：
 * 1. 进入项目模式（ProjectPage）：一次性展示项目全部不兼容实例，区分「可升级（询问是否升级）」与「不可升级（仅展示不兼容原因）」。
 * 2. 导入逐项模式（ImportProposalDialog）：对导入后待处理的非官方插件实例逐个弹窗确认升级或告知不兼容。
 */

import { useEffect, useState } from 'react'

import { Alert, Badge, Button, Dialog, Spinner } from '../../components/ui'
import { errorMessage, useI18n } from '../../i18n'
import type {
  PluginInstanceCompatibilityItem,
  PluginInstanceUpgradeFailure,
  ProjectPluginCompatibilityReport,
} from '../../types'
import { upgradeProjectPluginInstances } from './api'

const IMPORT_HANDLED_PREFIX = 'ies:import_plugin_compat_handled:'

export function markImportCompatHandled(projectId: number): void {
  try {
    sessionStorage.setItem(`${IMPORT_HANDLED_PREFIX}${projectId}`, '1')
  } catch {
    // ignore storage errors
  }
}

export function consumeImportCompatHandled(projectId: number): boolean {
  try {
    const key = `${IMPORT_HANDLED_PREFIX}${projectId}`
    const hit = sessionStorage.getItem(key) === '1'
    if (hit) sessionStorage.removeItem(key)
    return hit
  } catch {
    return false
  }
}

function instanceScopeLabel(
  item: PluginInstanceCompatibilityItem,
  t: (key: string, params?: Record<string, string | number>) => string,
): string {
  if (item.scope === 'data_generator') {
    return t('ies.plugin_compat.scope_data_generator', {
      name: item.dataset_name ?? `#${item.dataset_id ?? ''}`,
    })
  }
  return t('ies.plugin_compat.scope_calc_config', { slot: item.slot ?? item.kind })
}

export interface ProjectPluginCompatibilityDialogProps {
  open: boolean
  projectId: number
  report: ProjectPluginCompatibilityReport | null
  canUpgrade?: boolean
  onClose: () => void
  onUpgraded: (nextReport: ProjectPluginCompatibilityReport) => void
}

export function ProjectPluginCompatibilityDialog({
  open,
  projectId,
  report,
  canUpgrade = true,
  onClose,
  onUpgraded,
}: ProjectPluginCompatibilityDialogProps) {
  const { t } = useI18n()
  const [upgrading, setUpgrading] = useState(false)
  const [errorText, setErrorText] = useState<string | null>(null)
  const [failures, setFailures] = useState<PluginInstanceUpgradeFailure[]>([])

  useEffect(() => {
    setErrorText(null)
    setFailures([])
  }, [open, projectId])

  if (!open || !report) return null

  const upgradeable = report.items.filter((i) => i.status === 'upgradeable')
  const incompatible = report.items.filter((i) => i.status === 'incompatible')
  const hasUpgradeable = upgradeable.length > 0
  const allowUpgradeAction = canUpgrade && hasUpgradeable

  const handleUpgrade = async () => {
    if (upgrading || !hasUpgradeable) return
    setUpgrading(true)
    setErrorText(null)
    setFailures([])
    try {
      const res = await upgradeProjectPluginInstances(
        projectId,
        upgradeable.map((item) => item.instance_key),
      )
      setFailures(res.failed)
      onUpgraded(res.report)
      if (res.failed.length === 0 && res.report.compatible) {
        onClose()
      }
    } catch (err) {
      setErrorText(errorMessage(err))
    } finally {
      setUpgrading(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!upgrading) onClose()
      }}
      title={
        hasUpgradeable
          ? t('ies.plugin_compat.title_upgrade_prompt')
          : t('ies.plugin_compat.title_incompatible')
      }
      footer={
        <>
          {allowUpgradeAction ? (
            <Button variant="primary" disabled={upgrading} onClick={() => void handleUpgrade()}>
              {upgrading ? t('ies.plugin_compat.upgrading') : t('ies.plugin_compat.action_upgrade')}
            </Button>
          ) : null}
          <Button variant="secondary" disabled={upgrading} onClick={onClose}>
            {allowUpgradeAction ? t('ies.plugin_compat.action_later') : t('ies.common.close')}
          </Button>
        </>
      }
    >
      {upgrading ? (
        <div role="status" style={{ marginBottom: 'var(--ies-space-3)' }}>
          <Spinner label={t('ies.plugin_compat.upgrading')} />
        </div>
      ) : null}

      {errorText ? (
        <Alert variant="error" title={t('ies.plugin_compat.upgrade_failed')}>
          <p>{errorText}</p>
        </Alert>
      ) : null}

      {failures.length > 0 ? (
        <Alert variant="error" title={t('ies.plugin_compat.upgrade_partial_failed')}>
          <ul>
            {failures.map((f) => (
              <li key={f.instance_key}>
                <span className="ies-mono">{f.stable_id}</span>: {f.message}
              </li>
            ))}
          </ul>
        </Alert>
      ) : null}

      {hasUpgradeable ? (
        <div style={{ marginBottom: incompatible.length > 0 ? 'var(--ies-space-4)' : 0 }}>
          <Alert variant="warning" title={t('ies.plugin_compat.upgradeable_hint')} />
          <ul style={{ marginTop: 'var(--ies-space-2)', paddingLeft: '1.25rem' }}>
            {upgradeable.map((item) => (
              <li key={item.instance_key} style={{ marginBottom: 'var(--ies-space-2)' }}>
                <div>
                  <strong>{instanceScopeLabel(item, t)}</strong>{' '}
                  <span className="ies-mono">
                    {item.stable_id}: {item.instance_version} → {item.installed_version}
                  </span>{' '}
                  <Badge
                    variant="info"
                    label={
                      item.upgrade_mode === 'plugin_script'
                        ? t('ies.plugin_compat.mode_script')
                        : t('ies.plugin_compat.mode_auto')
                    }
                  />
                </div>
                <div className="ies-muted">{item.message}</div>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {incompatible.length > 0 ? (
        <div>
          <Alert variant="error" title={t('ies.plugin_compat.incompatible_hint')} />
          <ul style={{ marginTop: 'var(--ies-space-2)', paddingLeft: '1.25rem' }}>
            {incompatible.map((item) => (
              <li key={item.instance_key} style={{ marginBottom: 'var(--ies-space-2)' }}>
                <div>
                  <strong>{instanceScopeLabel(item, t)}</strong>{' '}
                  <span className="ies-mono">
                    {item.stable_id}@{item.instance_version}
                    {item.installed_version ? ` (local: ${item.installed_version})` : ''}
                  </span>
                </div>
                <div className="ies-muted">{item.message}</div>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </Dialog>
  )
}

export interface SequentialPluginCompatDialogProps {
  open: boolean
  projectId: number
  items: PluginInstanceCompatibilityItem[]
  onFinished: () => void
}

export function SequentialPluginCompatDialog({
  open,
  projectId,
  items,
  onFinished,
}: SequentialPluginCompatDialogProps) {
  const { t } = useI18n()
  const [index, setIndex] = useState(0)
  const [upgrading, setUpgrading] = useState(false)
  const [failedMsg, setFailedMsg] = useState<string | null>(null)

  useEffect(() => {
    setIndex(0)
    setFailedMsg(null)
  }, [open, projectId, items])

  if (!open || items.length === 0) return null

  const current = items[index]
  if (!current) return null

  const isLast = index >= items.length - 1
  const canUpgrade = current.status === 'upgradeable' && failedMsg === null

  const advance = () => {
    setFailedMsg(null)
    if (isLast) {
      setIndex(0)
      onFinished()
    } else {
      setIndex((prev) => prev + 1)
    }
  }

  const handleUpgradeCurrent = async () => {
    if (upgrading || !canUpgrade) return
    setUpgrading(true)
    setFailedMsg(null)
    try {
      const res = await upgradeProjectPluginInstances(projectId, [current.instance_key])
      if (res.failed.length > 0) {
        setFailedMsg(res.failed[0].message)
      } else {
        advance()
      }
    } catch (err) {
      setFailedMsg(errorMessage(err))
    } finally {
      setUpgrading(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!upgrading) advance()
      }}
      title={
        canUpgrade
          ? `${t('ies.plugin_compat.title_upgrade_prompt')} (${index + 1}/${items.length})`
          : `${t('ies.plugin_compat.title_incompatible')} (${index + 1}/${items.length})`
      }
      footer={
        <>
          {canUpgrade ? (
            <Button variant="primary" disabled={upgrading} onClick={() => void handleUpgradeCurrent()}>
              {upgrading ? t('ies.plugin_compat.upgrading') : t('ies.plugin_compat.action_upgrade')}
            </Button>
          ) : null}
          <Button variant="secondary" disabled={upgrading} onClick={advance}>
            {canUpgrade
              ? t('ies.plugin_compat.action_skip')
              : isLast
                ? t('ies.common.close')
                : t('ies.plugin_compat.action_next')}
          </Button>
        </>
      }
    >
      {upgrading ? (
        <div role="status" style={{ marginBottom: 'var(--ies-space-3)' }}>
          <Spinner label={t('ies.plugin_compat.upgrading')} />
        </div>
      ) : null}

      <p>
        <strong>{instanceScopeLabel(current, t)}</strong>:{' '}
        <span className="ies-mono">
          {current.stable_id}@{current.instance_version}
          {current.installed_version ? ` → ${current.installed_version}` : ''}
        </span>
      </p>

      {failedMsg ? (
        <Alert variant="error" title={t('ies.plugin_compat.title_incompatible')}>
          <p>{failedMsg}</p>
        </Alert>
      ) : canUpgrade ? (
        <Alert variant="warning" title={t('ies.plugin_compat.upgradeable_hint')}>
          <p>{current.message}</p>
        </Alert>
      ) : (
        <Alert variant="error" title={t('ies.plugin_compat.incompatible_hint')}>
          <p>{current.message}</p>
        </Alert>
      )}
    </Dialog>
  )
}
