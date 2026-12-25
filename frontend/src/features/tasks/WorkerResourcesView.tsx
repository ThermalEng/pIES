import { useI18n } from '../../i18n'
import type { WorkerResourceUsage } from '../../types'

/** Read-only deployment facts. Missing observation never blocks a task. */
export function WorkerResourcesView({ resources }: { resources?: WorkerResourceUsage }) {
  const { t } = useI18n()
  const amount = (bytes: number | null | undefined) => {
    return typeof bytes === 'number'
      ? `${(bytes / 1024 ** 3).toLocaleString(undefined, { maximumFractionDigits: 2 })} GiB`
      : t('ies.task.resources_unknown')
  }
  return (
    <section aria-label={t('ies.task.resources_title')} style={{ margin: 'var(--ies-space-3) 0' }}>
      <h3 style={{ fontSize: 'var(--ies-fs-sm)', fontWeight: 700 }}>{t('ies.task.resources_title')}</h3>
      <p style={{ fontSize: 'var(--ies-fs-sm)', color: 'var(--ies-color-text-secondary)' }}>
        {t('ies.task.resources_scope')}
      </p>
      {!resources ? <p>{t('ies.task.resources_not_observed')}</p> : (
        <dl className="ies-kv">
          <dt>{t('ies.task.resources_memory_limit')}</dt><dd>{amount(resources.memory_limit_bytes)}</dd>
        </dl>
      )}
    </section>
  )
}
