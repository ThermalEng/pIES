/**
 * 管理员审计面板(展示 useAdminAudit 状态机; 只读, 无写入)。
 *
 * 展示既有事件的时间/操作/操作者/对象身份与追溯字段; 名称不可得时显示
 * 真实 ID, 不查当前名字补历史。对象标识必须与对象类型一起筛选, 不得
 * 冒充项目过滤。加载/空集合/失败分别展示, 失败保留筛选并可重试。
 */

import { useEffect, useState } from 'react'

import { Alert, Badge, Button, Card, EmptyState, FormField, Input, Spinner, Table, TBody, TD, TH, THead, TR } from '../../../components/ui'
import { useI18n } from '../../../i18n'
import type { AuditEntry } from '../../../types'
import { useAdminAudit } from '../hooks/useAdminAudit'

/** 审计时间精确到秒（YYYY-MM-DD HH:mm:ss），便于区分同分钟内连续事件顺序。 */
function formatAuditDateTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/** 操作者展示: 类型恒保留(如 system), ID 缺席仅省略、不伪造用户。 */
function actorText(entry: AuditEntry): string {
  if (entry.actor_type === null) return '—'
  if (entry.actor_id === null) return entry.actor_type
  return `${entry.actor_type} #${entry.actor_id}`
}

function entityText(entry: AuditEntry): string {
  if (entry.entity_type === null || entry.entity_id === null) return '—'
  return `${entry.entity_type} #${entry.entity_id}`
}

function traceText(entry: AuditEntry): string {
  return entry.request_id ?? entry.trace_id ?? '—'
}

export function AdminAuditPanel({ title, subtitle }: { title?: string; subtitle?: string } = {}) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const { state, actions } = useAdminAudit()
  const [action, setAction] = useState('')
  const [entityType, setEntityType] = useState('')
  const [entityId, setEntityId] = useState('')
  const [entityIdError, setEntityIdError] = useState<string | null>(null)

  useEffect(() => {
    actions.search({})
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const applyFilters = () => {
    const act = action.trim()
    const et = entityType.trim()
    const eid = entityId.trim()
    if (eid !== '' && et === '') {
      setEntityIdError(t('ies.audit.entity_id_hint'))
      return
    }
    if (eid !== '' && !/^\d+$/.test(eid)) {
      setEntityIdError(t('ies.audit.entity_id_invalid'))
      return
    }
    setEntityIdError(null)
    actions.search({
      ...(act === '' ? {} : { action: act }),
      ...(et === '' ? {} : { entity_type: et }),
      ...(eid === '' ? {} : { entity_id: Number(eid) }),
    })
  }

  const resetFilters = () => {
    setAction('')
    setEntityType('')
    setEntityId('')
    setEntityIdError(null)
    actions.search({})
  }

  const showInitialLoading = state.loading && state.entries === null && state.error === null

  return (
    <>
      {title ? (
        <div className="ies-page-header" style={{ marginBottom: 0 }}>
          <div>
            <h1 className="ies-page-title">{title}</h1>
            {subtitle ? <p className="ies-page-subtitle">{subtitle}</p> : null}
          </div>
          <Button variant="secondary" size="sm" loading={state.loading} onClick={applyFilters}>
            {t('ies.common.refresh')}
          </Button>
        </div>
      ) : null}
      <Card
        title={zh ? '审计记录' : 'Audit records'}
        flush
        actions={
          state.entries !== null ? (
            <Badge
              label={zh ? `已加载 ${state.entries.length} 条` : `${state.entries.length} loaded`}
              variant="neutral"
              size="sm"
            />
          ) : undefined
        }
      >
      <div className="ies-audit-toolbar" role="group" aria-label={t('ies.audit.filters')}>
        <FormField label={t('ies.admin.audit_action')} htmlFor="audit-filter-action">
          <Input
            id="audit-filter-action"
            value={action}
            placeholder={zh ? '例如：project.version_created' : 'e.g. project.version_created'}
            onChange={(event) => setAction(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') applyFilters()
            }}
          />
        </FormField>
        <FormField label={t('ies.audit.entity_type')} htmlFor="audit-filter-entity-type">
          <Input
            id="audit-filter-entity-type"
            value={entityType}
            placeholder={zh ? '例如：project_version' : 'e.g. project_version'}
            onChange={(event) => setEntityType(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') applyFilters()
            }}
          />
        </FormField>
        <FormField label={t('ies.audit.entity_id')} htmlFor="audit-filter-entity-id" error={entityIdError}>
          <Input
            id="audit-filter-entity-id"
            value={entityId}
            placeholder={zh ? '数字 ID' : 'Numeric ID'}
            inputMode="numeric"
            invalid={entityIdError !== null}
            onChange={(event) => {
              setEntityId(event.target.value)
              setEntityIdError(null)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter') applyFilters()
            }}
          />
        </FormField>
        <div className="ies-flex">
          <Button variant="secondary" size="md" onClick={applyFilters}>
            {t('ies.audit.apply_filters')}
          </Button>
          <Button variant="ghost" size="md" onClick={resetFilters}>
            {t('ies.audit.reset_filters')}
          </Button>
        </div>
      </div>

      {showInitialLoading ? (
        <div className="ies-page-placeholder" role="status">
          <Spinner label={t('ies.common.loading')} />
        </div>
      ) : null}

      {state.error !== null && state.entries === null ? (
        <div style={{ padding: 'var(--ies-space-4)' }}>
          <Alert variant="error" title={t('ies.common.load_failed', { reason: state.error })}>
            <Button variant="secondary" size="sm" onClick={actions.retry}>
              {t('ies.common.retry')}
            </Button>
          </Alert>
        </div>
      ) : null}

      {state.entries !== null && state.entries.length === 0 && state.error === null ? (
        <EmptyState icon="info" title={t('ies.audit.empty')} />
      ) : null}

      {state.entries !== null && state.entries.length > 0 ? (
        <Table>
          <THead>
            <TR>
              <TH>{t('ies.admin.audit_time')}</TH>
              <TH>{t('ies.admin.audit_action')}</TH>
              <TH>{t('ies.admin.audit_actor')}</TH>
              <TH>{t('ies.audit.entity')}</TH>
              <TH>{t('ies.audit.trace')}</TH>
            </TR>
          </THead>
          <TBody>
            {state.entries.map((entry) => (
              <TR key={entry.id} data-entry-id={entry.id}>
                <TD className="ies-col-nowrap ies-mono">
                  <span title={entry.occurred_at}>{formatAuditDateTime(entry.occurred_at)}</span>
                </TD>
                <TD className="ies-mono">{entry.action}</TD>
                <TD className="ies-col-nowrap ies-mono">{actorText(entry)}</TD>
                <TD className="ies-col-nowrap ies-mono">{entityText(entry)}</TD>
                <TD className="ies-mono ies-text-note">{traceText(entry)}</TD>
              </TR>
            ))}
          </TBody>
        </Table>
      ) : null}

      {state.error !== null && state.entries !== null ? (
        <div style={{ padding: 'var(--ies-space-4)' }}>
          <Alert variant="error" title={t('ies.common.load_failed', { reason: state.error })}>
            <Button variant="secondary" size="sm" onClick={actions.retry}>
              {t('ies.common.retry')}
            </Button>
          </Alert>
        </div>
      ) : null}

      {state.nextCursor !== null && state.error === null ? (
        <div className="ies-projects__loadmore" style={{ padding: 'var(--ies-space-4)' }}>
          <Button variant="secondary" loading={state.loadingMore} onClick={actions.loadMore}>
            {t('ies.common.more')}
          </Button>
        </div>
      ) : null}
      </Card>
    </>
  )
}
