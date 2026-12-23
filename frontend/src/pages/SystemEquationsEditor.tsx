import { useEffect, useState } from 'react'
import { parseDocument, stringify } from 'yaml'
import { getProject, putDraftCommands } from '../features/projects'
import { Alert, Badge, Button, Card, FormField, Textarea } from '../components/ui'
import { errorMessage, useI18n } from '../i18n'

/** Complete document view, not an allocation-policy or device-specific form. */
export default function SystemEquationsEditor({ projectId }: { projectId: number }) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const [text, setText] = useState('')
  const [revision, setRevision] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [configured, setConfigured] = useState(false)
  const [expanded, setExpanded] = useState(false)

  async function load() {
    setBusy(true)
    setError(null)
    try {
      const project = await getProject(projectId)
      const sysEq = project.draft!.system_equations ?? {}
      const outputs = project.draft!.outputs ?? { series: [], metrics: [], system_series: [] }
      const hasConfig =
        (typeof sysEq === 'object' && sysEq !== null && Object.keys(sysEq).length > 0)
        || (Array.isArray(outputs.system_series) && outputs.system_series.length > 0)
      setConfigured(hasConfig)
      if (hasConfig) setExpanded(true)
      setText(stringify({ system_equations: sysEq, outputs }, { lineWidth: 0 }))
      setRevision(project.draft!.revision)
      setSaved(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally { setBusy(false) }
  }

  useEffect(() => { void load() }, [projectId])

  async function save() {
    if (revision === null) return
    setBusy(true)
    setError(null)
    setSaved(false)
    try {
      const document = parseDocument(text, { uniqueKeys: true })
      if (document.errors.length) throw document.errors[0]
      const payload = document.toJS() as Record<string, unknown>
      const result = await putDraftCommands(projectId, [{ type: 'assembly.set_system_equations', payload }])
      setRevision(result.revision)
      const sysEq = payload.system_equations
      const outputs = payload.outputs as Record<string, unknown> | undefined
      const hasConfig =
        (typeof sysEq === 'object' && sysEq !== null && Object.keys(sysEq).length > 0)
        || (Array.isArray(outputs?.system_series) && outputs.system_series.length > 0)
      setConfigured(hasConfig)
      setSaved(true)
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return (
    <Card
      title={zh ? '高级：跨设备系统技术方程（可选）' : 'Advanced: Cross-Device System Equations (Optional)'}
      actions={(
        <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
          {configured ? (
            <Badge size="sm" variant="info" label={zh ? '已配置' : 'Configured'} />
          ) : null}
          <Badge size="sm" variant="neutral" label={zh ? '独立保存至项目草稿' : 'Saves separately to project draft'} />
          <Button
            type="button"
            size="sm"
            variant="secondary"
            onClick={() => setExpanded((prev) => !prev)}
          >
            {expanded ? (zh ? '收起' : 'Collapse') : (zh ? '展开编辑' : 'Expand')}
          </Button>
        </div>
      )}
    >
      {!expanded ? (
        <p className="ies-text-secondary" style={{ margin: 0 }}>
          {zh
            ? '常规项目无需编写跨设备系统技术方程；仅在需要额外多设备耦合方程或系统级输出序列时展开配置。'
            : 'Most projects do not need cross-device system equations; expand only when defining custom multi-device coupling equations or system output series.'}
        </p>
      ) : (
        <>
          <p className="ies-text-secondary ies-mb-2">{t('ies.system.hint')}</p>
          {error && <Alert variant="error">{error}</Alert>}
          {saved && <Alert variant="success">{t('ies.system.saved')}</Alert>}
          <FormField label={t('ies.system.document')} htmlFor="system-equations-yaml">
            <Textarea
              id="system-equations-yaml"
              className="ies-code-textarea"
              value={text}
              rows={7}
              spellCheck={false}
              disabled={busy || revision === null}
              onChange={(event) => { setText(event.target.value); setSaved(false) }}
            />
          </FormField>
          <div className="ies-flex ies-flex--wrap ies-mt-3">
            <Button variant="secondary" disabled={busy || revision === null} onClick={() => void save()}>{t('ies.system.save')}</Button>
            <Button variant="secondary" disabled={busy} onClick={() => void load()}>{t('ies.system.reload')}</Button>
            <span className="ies-text-note">
              {zh
                ? '系统方程独立保存至项目草稿，与上方「保存规划配置」互不影响。'
                : 'Saved separately to the project draft, independent of "Save planning config".'}
            </span>
          </div>
        </>
      )}
    </Card>
  )
}
