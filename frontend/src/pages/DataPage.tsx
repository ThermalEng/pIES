/** 工作台数据管理与标准 step 序列预览。 */

import { useEffect, useRef, useState } from 'react'
import { readAndDecideHead } from './uploadHeadScan'

import {
  downloadTemplate as downloadDatasetTemplate,
  importProjectSeedDataset,
  listDatasets,
  listVersions,
  uploadDataset,
  createSampleDataset,
  datasetProfile,
} from '../features/datasets'
import { listEcosystemArtifacts } from '../features/customization'
import type { LocalArtifactDto } from '../features/customization'
import { downloadBlob } from '../shared/download'
import { DiagnosticsList } from '../components/DiagnosticsList'
import { useWorkbench } from './workbench'
import { BarChart, LineChart } from '../components/charts'
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Dialog,
  EmptyState,
  FileInput,
  FormField,
  Input,
  Select,
  Spinner,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from '../components/ui'
import { errorMessage, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import {
  RESOLUTION_OPTIONS,
  resolutionOption,
} from '../lib/datasetCsv'
import { formatDateTime, formatPercent } from '../lib/format'
import type { Dataset, DatasetUsageRef, DatasetVersion, Diagnostic, DraftDatasetUsage, Project } from '../types'

interface VersionedUsageRef {
  device: string
  target: string
  kind: 'device' | 'price'
  column?: string
  versionNo?: number
}

function versionUsageRefs(
  usage: DraftDatasetUsage | undefined,
  version: DatasetVersion | undefined,
): DatasetUsageRef[] {
  if (!usage || !version) return []
  const out: DatasetUsageRef[] = []
  const seen = new Set<string>()
  for (const ref of usage.byVersionId[version.id] ?? []) {
    const key = `${ref.device}.${ref.target}:${ref.column ?? ''}`
    if (!seen.has(key)) {
      seen.add(key)
      out.push(ref)
    }
  }
  const oid = version.quality_report?.price_object_id
  if (oid) {
    for (const ref of usage.byPriceOid[oid] ?? []) {
      const key = `${ref.device}.${ref.target}`
      if (!seen.has(key)) {
        seen.add(key)
        out.push(ref)
      }
    }
  }
  return out
}

function datasetUsageRefs(
  usage: DraftDatasetUsage | undefined,
  versionList: readonly DatasetVersion[],
): VersionedUsageRef[] {
  if (!usage || versionList.length === 0) return []
  const multiVersion = versionList.length > 1
  const sorted = [...versionList].sort((a, b) => b.version_no - a.version_no)
  const out: VersionedUsageRef[] = []
  const seen = new Set<string>()
  for (const v of sorted) {
    for (const ref of versionUsageRefs(usage, v)) {
      const key = `${ref.device}.${ref.target}:${ref.column ?? ''}@v${v.version_no}`
      if (!seen.has(key)) {
        seen.add(key)
        out.push(multiVersion ? { ...ref, versionNo: v.version_no } : ref)
      }
    }
  }
  return out
}

function UsageCell({ refs }: { refs: readonly VersionedUsageRef[] }) {
  if (refs.length === 0) {
    return (
      <div className="ies-flex" style={{ flexWrap: 'wrap' }}>
        <Badge label={pt('ies.data.unused')} variant="neutral" icon="info" />
      </div>
    )
  }
  const labels = refs.map((r) => {
    const colSuffix = r.column ? ` [${r.column}]` : ''
    return r.versionNo !== undefined
      ? `${r.device}.${r.target}${colSuffix} (v${r.versionNo})`
      : `${r.device}.${r.target}${colSuffix}`
  })
  const visible = labels.slice(0, 3)
  const extra = labels.length - visible.length
  return (
    <div className="ies-stack" style={{ gap: '4px' }} title={labels.join(', ')}>
      <div className="ies-flex" style={{ flexWrap: 'wrap' }}>
        <Badge label={pt('ies.data.in_use', { count: refs.length })} variant="success" icon="check" />
      </div>
      <div className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)', color: 'var(--ies-color-text-secondary)' }}>
        {visible.join(', ')}
        {extra > 0 ? ` +${extra}` : ''}
      </div>
    </div>
  )
}

const SOURCE_CATEGORY_LABELS: Record<string, [string, string]> = {
  builtin_sample: ['内置样例', 'Built-in sample'],
  user_upload: ['用户上传', 'User upload'],
  mcp_upload: ['MCP 上传', 'MCP upload'],
  imported: ['项目包导入', 'Package import'],
  prototype_seed: ['设备原型示例 (prototype_seed)', 'Prototype seed'],
}

function isPrototypeSeedProvenance(provenance: Record<string, unknown> | null): boolean {
  if (!provenance) return false
  if (provenance.source_category === 'prototype_seed') return true
  return typeof provenance.conversion_note === 'string' && provenance.conversion_note.startsWith('seed:')
}

function provenanceSummary(provenance: Record<string, unknown> | null, zh: boolean): string {
  if (!provenance) return '—'
  const rawCategory =
    typeof provenance.source_category === 'string'
      ? provenance.source_category
      : typeof provenance.source === 'string'
        ? provenance.source
        : ''
  const category = rawCategory ? (SOURCE_CATEGORY_LABELS[rawCategory]?.[zh ? 0 : 1] ?? rawCategory) : ''
  const note = typeof provenance.conversion_note === 'string' ? provenance.conversion_note : ''
  return [category, note].filter((v) => v.length > 0).join(' · ') || '—'
}

/** 最新版本质量摘要徽章(文字 + 图标 + 形状三重编码)。 */
function QualityBadge({ version }: { version: DatasetVersion | undefined }) {
  const q = version?.quality_report
  if (!q) return <Badge label="—" variant="neutral" />
  const missing = q.missing_rate ?? 0
  const outlier = q.outlier_rate ?? 0
  const notes = q.interpolation_notes?.length ?? 0
  const stats = `${pt('ies.data.missing_rate')} ${formatPercent(missing)} · ${pt('ies.data.outlier_rate')} ${formatPercent(outlier)}`
  if (missing > 0.01 || outlier > 0.01) {
    return <Badge label={stats} variant="warning" icon="warning" />
  }
  if (notes > 0) {
    return (
      <Badge
        label={`${stats} · ${pt('ies.data.interpolation_notes')} ${notes}`}
        variant="info"
        icon="info"
      />
    )
  }
  return <Badge label={pt('ies.data.quality_good')} variant="success" icon="check" />
}

// ---------------------------------------------------------------------------
// 上传结果
// ---------------------------------------------------------------------------

interface UploadOutcome {
  version: DatasetVersion
  diagnostics: Diagnostic[]
}

function runUpload(opts: {
  projectId?: number
  name: string
  description?: string
  resolution: string
  license?: string
  conversionNote: string
  file: File
}): Promise<UploadOutcome> {
  return uploadDataset({
    project_id: opts.projectId,
    name: opts.name,
    description: opts.description || undefined,
    timeline: resolutionOption(opts.resolution).timeline,
    resolution: opts.resolution,
    license: opts.license || undefined,
    conversion_note: opts.conversionNote.trim() || undefined,
    file: opts.file,
  }).then((version) => ({ version, diagnostics: version.diagnostics ?? [] }))
}

/** 价格对象 ID 复制小块（DataPage 局部复用，非通用框架）。

成功态只在真实复制成功后出现：优先 Clipboard API，缺失或拒绝时
回退框选 + execCommand（返回 true 才算成功）；均失败则给出可见的
失败反馈，不显示“已复制”。
*/
function OidCopy({ value, inputId }: { value: string; inputId: string }) {
  const [status, setStatus] = useState<'idle' | 'ok' | 'failed'>('idle')
  async function copy() {
    setStatus('idle')
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(value)
        setStatus('ok')
        return
      }
    } catch {
      // Clipboard 不可用或被拒绝，继续走框选回退。
    }
    try {
      const el = document.getElementById(inputId)
      if (el instanceof HTMLInputElement) {
        el.focus()
        el.select()
        if (document.execCommand('copy')) {
          setStatus('ok')
          return
        }
      }
    } catch {
      // 框选复制失败，下面统一报失败。
    }
    setStatus('failed')
  }
  return (
    <div className="ies-flex" style={{ flexWrap: 'wrap', alignItems: 'center' }}>
      <Input id={inputId} value={value} readOnly aria-label={pt('ies.data.price_object_id')} />
      <Button variant="secondary" onClick={() => void copy()}>
        {status === 'ok' ? pt('ies.data.copied') : pt('ies.data.copy')}
      </Button>
      {status === 'failed' ? (
        <span className="ies-form-message" role="alert">{pt('ies.data.copy_failed')}</span>
      ) : null}
    </div>
  )
}

/** 上传结果面板:质量报告摘要 + 阻断/警告诊断 + 引用状态。 */
function UploadResultPanel({ result }: { result: UploadOutcome }) {
  const { version, diagnostics } = result
  const q = version.quality_report
  const blocking = diagnostics.filter((d) => d.blocking || d.severity === 'blocking').length
  return (
    <div className="ies-upload-result">
      <div className="ies-flex" style={{ flexWrap: 'wrap' }}>
        <Badge label={`v${version.version_no}`} variant="primary" />
        <Badge label={`${pt('ies.data.resolution')}: ${version.resolution}`} variant="neutral" />
        {version.license ? <Badge label={version.license} variant="neutral" /> : null}
        <Badge label={pt('ies.data.unused')} variant="neutral" />
      </div>
      {q?.price_object_id ? (
        <div style={{ margin: 'var(--ies-space-2) 0' }}>
          <span className="ies-form-message">{pt('ies.data.price_object_id')}:</span>
          <OidCopy value={q.price_object_id} inputId="price-oid-result" />
        </div>
      ) : null}
      <div className="ies-flex" style={{ flexWrap: 'wrap', margin: 'var(--ies-space-2) 0' }}>
        <span className="ies-form-message">
          {pt('ies.data.missing_rate')}: {q ? formatPercent(q.missing_rate) : '—'}
        </span>
        <span className="ies-form-message">
          {pt('ies.data.outlier_rate')}: {q ? formatPercent(q.outlier_rate) : '—'}
        </span>
        {q?.interpolation_notes
          ? q.interpolation_notes.map((note) => (
              <span key={note} className="ies-mono">
                {note}
              </span>
            ))
          : null}
      </div>
      {blocking > 0 ? (
        <Alert variant="error" title={pt('ies.data.blocking_unresolved')}>
          {pt('ies.data.fix_and_reupload')}
        </Alert>
      ) : (
        <Alert variant="success" title={pt('ies.data.validation_passed')} />
      )}
      {diagnostics.length > 0 ? (
        <div style={{ marginTop: 'var(--ies-space-3)' }}>
          <h4 className="ies-config-section-title">{pt('ies.data.diagnostics')}</h4>
          <DiagnosticsList diagnostics={diagnostics} />
        </div>
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 上传对话框
// ---------------------------------------------------------------------------

interface UploadDialogProps {
  projectId?: number
  open: boolean
  onClose: () => void
  onUploaded: () => void
}

function UploadDialog({ projectId, open, onClose, onUploaded }: UploadDialogProps) {
  const { t, locale } = useI18n()
  const [name, setName] = useState('')
  const [conversionNote, setConversionNote] = useState('')
  const [license, setLicense] = useState('')
  const [description, setDescription] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [schemaMode, setSchemaMode] = useState<'generic' | 'device-data' | 'price-series'>('generic')
  const [fileResolution, setFileResolution] = useState<string | null>(null)
  const [scanning, setScanning] = useState(false)
  const [headUnreadable, setHeadUnreadable] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<UploadOutcome | null>(null)
  const [error, setError] = useState<string | null>(null)
  const inspectSeqRef = useRef(0)

  useEffect(() => {
    if (!open) return
    inspectSeqRef.current += 1
    setName('')
    setConversionNote('')
    setLicense('')
    setDescription('')
    setFile(null)
    setSchemaMode('generic')
    setFileResolution(null)
    setScanning(false)
    setHeadUnreadable(false)
    setBusy(false)
    setResult(null)
    setError(null)
  }, [open])

  function inspectFile(selected: File | null) {
    const seq = ++inspectSeqRef.current
    setFile(selected)
    setSchemaMode('generic')
    setFileResolution(null)
    setHeadUnreadable(false)
    setError(null)
    if (!selected) {
      setScanning(false)
      return
    }
    setScanning(true)
    void readAndDecideHead(selected).then(
      (decision) => {
        if (inspectSeqRef.current !== seq) return
        setScanning(false)
        if (decision.mode === 'device-data' || decision.mode === 'price-series') {
          setSchemaMode(decision.mode)
          setFileResolution(decision.resolution)
        } else {
          setError(locale === 'zh' ? '请选择带文件头的 ies.device-data 或 ies.price-series CSV。' : 'Select an ies.device-data or ies.price-series CSV with schema metadata.')
        }
      },
      () => {
        if (inspectSeqRef.current !== seq) return
        setScanning(false)
        setHeadUnreadable(true)
        setError(pt('ies.data.file_head_unreadable'))
      },
    )
  }

  async function submit() {
    if (!file || !fileResolution || scanning || headUnreadable) return
    if (!name.trim()) {
      setError(t('ies.common.required_field'))
      return
    }
    if (!file) {
      setError(pt('ies.data.file_required'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const res = await runUpload({
        projectId, name, description, resolution: fileResolution, license, conversionNote, file,
      })
      setResult(res)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t('ies.data.upload')}
      size="lg"
      footer={
        result ? (
          <>
            <Button variant="secondary" onClick={() => setResult(null)}>
              {t('ies.data.upload')}
            </Button>
            <Button
              variant="primary"
              onClick={() => {
                onClose()
                onUploaded()
              }}
            >
              {t('ies.common.ok')}
            </Button>
          </>
        ) : (
          <>
            <Button variant="secondary" onClick={onClose}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="primary" loading={busy || scanning} onClick={() => void submit()} disabled={busy || !fileResolution || scanning || headUnreadable}>
              {t('ies.data.upload')}
            </Button>
          </>
        )
      }
    >
      {result ? (
        <UploadResultPanel result={result} />
      ) : (
        <>
          <div className="ies-meta-grid">
            <FormField label={t('ies.common.name')} required htmlFor="dset-name">
              <Input
                id="dset-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={locale === 'zh' ? '例如：园区负荷 2025' : 'e.g. Campus Load 2025'}
              />
            </FormField>
            {fileResolution ? (
              <FormField label={pt('ies.data.file_resolution')} htmlFor="dset-res-ro">
                <Input id="dset-res-ro" value={fileResolution} readOnly />
              </FormField>
            ) : null}
          </div>
          <FormField label={locale === 'zh' ? '来源与转换说明' : 'Source and conversion notes'} htmlFor="dset-conversion">
            <Input id="dset-conversion" value={conversionNote} onChange={(e) => setConversionNote(e.target.value)} />
          </FormField>
          <div className="ies-meta-grid">
            <FormField label={pt('ies.data.license')} htmlFor="dset-license">
              <Input id="dset-license" value={license} onChange={(e) => setLicense(e.target.value)} placeholder="CC-BY-4.0" />
            </FormField>
            <FormField label={t('ies.common.description')} htmlFor="dset-desc">
              <Input id="dset-desc" value={description} onChange={(e) => setDescription(e.target.value)} />
            </FormField>
          </div>
          {schemaMode === 'device-data' && fileResolution ? (
            <Alert variant="info" title={pt('ies.data.step_file_mode')}>
              {pt('ies.data.step_file_note')}
            </Alert>
          ) : null}
          {schemaMode === 'price-series' && fileResolution ? (
            <Alert variant="info" title={pt('ies.data.price_file_mode')}>
              {pt('ies.data.price_file_note')}
            </Alert>
          ) : null}
          <FormField
            label={pt('ies.data.file')}
            required
            htmlFor="dset-file"
            hint={
              locale === 'zh'
                ? '仅支持带标准元数据头的 ies.device-data 或 ies.price-series CSV（分辨率须与项目基准一致）。'
                : 'Supports ies.device-data or ies.price-series CSV with schema header matching project resolution.'
            }
          >
            <FileInput
              id="dset-file"
              accept=".csv,text/csv"
              fileName={file?.name ?? null}
              onChange={(e) => inspectFile(e.target.files?.[0] ?? null)}
            />
          </FormField>
          {error ? <Alert variant="error">{error}</Alert> : null}
        </>
      )}
    </Dialog>
  )
}

// ---------------------------------------------------------------------------
// 内置样例数据对话框
// ---------------------------------------------------------------------------

interface SampleDialogProps {
  projectId?: number
  projectResolution: string
  open: boolean
  onClose: () => void
  onUploaded: () => void
}

function SampleDialog({ projectId, projectResolution, open, onClose, onUploaded }: SampleDialogProps) {
  const { t, locale } = useI18n()
  const [name, setName] = useState('')
  const [resolution, setResolution] = useState(projectResolution)
  const [kind, setKind] = useState<'device' | 'price'>('device')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<UploadOutcome | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    setName('')
    setResolution(projectResolution)
    setKind('device')
    setBusy(false)
    setResult(null)
    setError(null)
  }, [open, projectResolution])

  async function generate() {
    setBusy(true)
    setError(null)
    try {
      if (projectId === undefined) return
      const suggestedName = kind === 'price'
        ? (locale === 'zh' ? '分时电价样例' : 'Time-of-use tariff sample')
        : (locale === 'zh' ? '电负荷样例' : 'Electric load sample')
      const version = await createSampleDataset(projectId, name.trim() || suggestedName, resolution, kind)
      setResult({ version, diagnostics: [] })
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={pt('ies.data.sample_title')}
      size="md"
      footer={
        result ? (
          <>
            <Button variant="secondary" onClick={() => setResult(null)}>
              {t('ies.data.upload')}
            </Button>
            <Button
              variant="primary"
              onClick={() => {
                onClose()
                onUploaded()
              }}
            >
              {t('ies.common.ok')}
            </Button>
          </>
        ) : (
          <>
            <Button variant="secondary" onClick={onClose}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="primary" loading={busy} onClick={() => void generate()} disabled={busy}>
              {pt('ies.data.sample_upload')}
            </Button>
          </>
        )
      }
    >
      {result ? (
        <UploadResultPanel result={result} />
      ) : (
        <>
          <Alert variant="info">{pt('ies.data.sample_desc')}</Alert>
          <div style={{ marginTop: 'var(--ies-space-4)' }}>
            <FormField label={t('ies.common.name')} htmlFor="sample-name">
              <Input id="sample-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="园区示例数据" />
            </FormField>
            <FormField
              label={pt('ies.data.resolution')}
              htmlFor="sample-res"
            >
              <Select id="sample-res" value={resolution} onChange={(e) => setResolution(e.target.value)}>
                {RESOLUTION_OPTIONS.map((r) => (
                  <option key={r.value} value={r.value}>
                    {pt(`ies.data.resolution_${r.value}`)}
                  </option>
                ))}
              </Select>
            </FormField>
            <FormField label={locale === 'zh' ? '序列类型' : 'Series type'} htmlFor="sample-kind">
              <Select id="sample-kind" value={kind} onChange={(e) => setKind(e.target.value === 'price' ? 'price' : 'device')}>
                <option value="device">{locale === 'zh' ? '电负荷功率' : 'Electric load power'}</option>
                <option value="price">{locale === 'zh' ? '分时日电价' : 'Daily time-of-use tariff'}</option>
              </Select>
            </FormField>
          </div>
          {error ? <Alert variant="error">{error}</Alert> : null}
        </>
      )}
    </Dialog>
  )
}

// ---------------------------------------------------------------------------
// 版本历史与质量报告详情
// ---------------------------------------------------------------------------

function VersionDetail({ version }: { version: DatasetVersion }) {
  const { t } = useI18n()
  const q = version.quality_report
  return (
    <div style={{ marginTop: 'var(--ies-space-4)' }}>
      <h3 className="ies-config-section-title" style={{ marginTop: 0 }}>
        {pt('ies.data.version_detail')} v{version.version_no}
      </h3>
      <div className="ies-meta-grid">
        <div>
          <h4 className="ies-config-section-title" style={{ marginTop: 0 }}>
            {pt('ies.data.quality')}
          </h4>
          <div className="ies-flex" style={{ flexWrap: 'wrap' }}>
            <span className="ies-form-message">
              {pt('ies.data.missing_rate')}: {q ? formatPercent(q.missing_rate) : '—'}
            </span>
            <span className="ies-form-message">
              {pt('ies.data.outlier_rate')}: {q ? formatPercent(q.outlier_rate) : '—'}
            </span>
          </div>
          {q?.price_object_id ? (
            <div style={{ marginTop: 'var(--ies-space-2)' }}>
              <span className="ies-form-message">{pt('ies.data.price_object_id')}:</span>
              <OidCopy value={q.price_object_id} inputId="price-oid-detail" />
            </div>
          ) : null}
          {q?.interpolation_notes?.length ? (
            <ul style={{ margin: 'var(--ies-space-2) 0 0', paddingLeft: 'var(--ies-space-4)' }}>
              {q.interpolation_notes.map((note) => (
                <li key={note} className="ies-mono">
                  {note}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
        <div>
          <h4 className="ies-config-section-title" style={{ marginTop: 0 }}>
            {pt('ies.data.provenance_detail')}
          </h4>
          <pre className="ies-pre">{version.provenance ? JSON.stringify(version.provenance, null, 2) : '—'}</pre>
        </div>
      </div>
      <h4 className="ies-config-section-title">{t('ies.data.fields')}</h4>
      <Table>
        <THead>
          <TR>
            <TH>{t('ies.common.name')}</TH>
            <TH>{t('ies.common.type')}</TH>
            <TH>{t('ies.data.field_unit')}</TH>
            <TH>{t('ies.common.description')}</TH>
          </TR>
        </THead>
        <TBody>
          {Object.entries(version.fields ?? {}).map(([fieldName, f]) => (
            <TR key={fieldName}>
              <TD>
                <span className="ies-mono">{fieldName}</span>
              </TD>
              <TD>{f.type}</TD>
              <TD>{f.unit ?? '—'}</TD>
              <TD>{f.description ?? '—'}</TD>
            </TR>
          ))}
        </TBody>
      </Table>
    </div>
  )
}

function VersionsDialog({
  dataset,
  versions,
  usage,
  open,
  onClose,
}: {
  dataset: Dataset | null
  versions: DatasetVersion[]
  usage: DraftDatasetUsage | undefined
  open: boolean
  onClose: () => void
}) {
  const { t } = useI18n()
  const [selected, setSelected] = useState<DatasetVersion | null>(null)

  useEffect(() => {
    if (open) setSelected(null)
  }, [open])

  const sorted = [...versions].sort((a, b) => b.version_no - a.version_no)

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`${dataset?.name ?? ''} · ${t('ies.data.versions')}`}
      size="lg"
      footer={
        <Button variant="primary" onClick={onClose}>
          {t('ies.common.close')}
        </Button>
      }
    >
      <Table>
        <THead>
          <TR>
            <TH>#</TH>
            <TH>{t('ies.common.created_at')}</TH>
            <TH>{t('ies.data.timeline')}</TH>
            <TH>{pt('ies.data.resolution')}</TH>
            <TH>{pt('ies.data.quality')}</TH>
            <TH>{pt('ies.data.license')}</TH>
            <TH>{pt('ies.data.usage')}</TH>
          </TR>
        </THead>
        <TBody>
          {sorted.length === 0 ? (
            <TR>
              <TD colSpan={7}>{pt('ies.data.no_versions')}</TD>
            </TR>
          ) : (
            sorted.map((v) => {
              const refs = versionUsageRefs(usage, v)
              return (
                <TR key={v.id} clickable onClick={() => setSelected(v)}>
                  <TD>
                    <div className="ies-flex">
                      <Badge label={`v${v.version_no}`} variant={selected?.id === v.id ? 'primary' : 'neutral'} />
                      {v.version_no === sorted[0].version_no ? (
                        <Badge label={pt('ies.data.latest')} variant="success" size="sm" />
                      ) : null}
                    </div>
                  </TD>
                  <TD>{formatDateTime(v.created_at)}</TD>
                  <TD>{t(`ies.data.timeline_${v.timeline}`)}</TD>
                  <TD>
                    <span className="ies-mono">{v.resolution}</span>
                  </TD>
                  <TD>
                    <QualityBadge version={v} />
                  </TD>
                  <TD>{v.license ?? '—'}</TD>
                  <TD>
                    <UsageCell refs={refs} />
                  </TD>
                </TR>
              )
            })
          )}
        </TBody>
      </Table>
      {selected ? <VersionDetail version={selected} /> : null}
    </Dialog>
  )
}

// ---------------------------------------------------------------------------
// 数据预览
// ---------------------------------------------------------------------------

const PROFILE_METRICS: Record<string, [string, string]> = {
  minimum: ['最小值', 'Minimum'],
  maximum: ['最大值', 'Maximum'],
  mean: ['平均值', 'Mean'],
  minimum_step: ['最小值步', 'Minimum step'],
  maximum_step: ['最大值步', 'Maximum step'],
  zero_fraction: ['零值比例', 'Zero fraction'],
  longest_flat_steps: ['最长恒定段（步）', 'Longest flat segment (steps)'],
  integrated_energy_kwh: ['积分能量（kWh）', 'Integrated energy (kWh)'],
  load_factor: ['负荷率', 'Load factor'],
  total_energy: ['合计能量', 'Total energy'],
  price_spread: ['峰谷价差', 'Peak-to-valley spread'],
  irradiation_kwh_m2: ['累计辐照量（kWh/m²）', 'Integrated irradiation (kWh/m²)'],
  peak_sun_hours: ['峰值日照时数', 'Peak sun hours'],
  equivalent_full_load_hours: ['等效满发小时', 'Equivalent full-load hours'],
}

const PROFILE_SERIES_UNIT_METRICS = new Set(['minimum', 'maximum', 'mean', 'total_energy', 'price_spread'])

function PreviewDialog({ dataset, versions, projectId, onClose }: {
  dataset: Dataset
  versions: DatasetVersion[]
  projectId: number
  onClose: () => void
}) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const [versionNo, setVersionNo] = useState(versions[0]?.version_no)
  const [column, setColumn] = useState('')
  const [window, setWindow] = useState('first_week')
  const [start, setStart] = useState('')
  const [appliedStart, setAppliedStart] = useState('')
  const [result, setResult] = useState<Awaited<ReturnType<typeof datasetProfile>> | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (versionNo === undefined) return
    let cancelled = false
    setError(null)
    datasetProfile(projectId, dataset.id, versionNo, { column, window, start: appliedStart })
      .then((data) => { if (!cancelled) setResult(data) })
      .catch((err) => { if (!cancelled) setError(errorMessage(err)) })
    return () => { cancelled = true }
  }, [projectId, dataset.id, versionNo, column, window, appliedStart])

  const profile = result?.profile
  const label = result?.column ?? ''
  const color = 'var(--ies-primary, #286fb2)'
  return (
    <Dialog
      open onClose={onClose}
      title={dataset.name + ' · ' + (zh ? '质量概览与原步预览' : 'Quality profile and step preview')}
      size="lg"
      footer={<Button variant="primary" onClick={onClose}>{t('ies.common.close')}</Button>}
    >
      <FormField label={zh ? '版本' : 'Version'} htmlFor="profile-version">
        <Select id="profile-version" value={versionNo ?? ''} onChange={(e) => {
          setResult(null)
          setColumn('')
          setVersionNo(Number(e.target.value))
        }}>
          {versions.map((v) => <option key={v.id} value={v.version_no}>v{v.version_no}</option>)}
        </Select>
      </FormField>
      {error ? <Alert variant="error">{error}</Alert> : null}
      {!result && !error && versionNo !== undefined ? <Spinner /> : null}
      {result && !profile ? (
        <Alert variant="info">{zh ? '请上传标准 step 版本以查看序列概览。' : 'Upload a standard step version to view its profile.'}</Alert>
      ) : null}
      {profile ? (
        <>
          <div className="ies-form-grid">
            <FormField label={zh ? '数据列' : 'Series column'} htmlFor="profile-column">
              <Select id="profile-column" value={label} onChange={(e) => setColumn(e.target.value)}>
                {result.columns.map((name) => <option key={name}>{name}</option>)}
              </Select>
            </FormField>
            <FormField label={zh ? '代表窗口' : 'Representative window'} htmlFor="profile-window">
              <Select id="profile-window" value={window} onChange={(e) => {
                setWindow(e.target.value)
                setStart('')
                setAppliedStart('')
              }}>
                <option value="first_week">{zh ? '首周' : 'First week'}</option>
                <option value="peak_day">{zh ? '峰值日' : 'Peak day'}</option>
                <option value="peak_week">{zh ? '峰值周' : 'Peak week'}</option>
                <option value="valley_week">{zh ? '谷值周' : 'Valley week'}</option>
              </Select>
            </FormField>
          </div>
          <form className="ies-form-row--end ies-mb-3" onSubmit={(event) => { event.preventDefault(); setAppliedStart(start) }}>
            <FormField label={zh ? '指定起始 step' : 'Start step'} htmlFor="profile-start">
              <Input id="profile-start" type="number" min={0} max={profile.row_count - 1} step={1} value={start}
                onChange={(event) => setStart(event.target.value)} />
            </FormField>
            <Button type="submit" variant="secondary" size="md">{zh ? '定位' : 'Go to step'}</Button>
          </form>
          <LineChart ariaLabel={zh ? '原分辨率曲线' : 'Original-resolution curve'} xLabel="step"
            xOffset={profile.start_step} yLabel={profile.unit}
            maxPoints={profile.values.length} series={[{ key: label, label, color, values: profile.values }]} />
          <p className="ies-text-note ies-mono ies-mt-2">step {profile.start_step}–{profile.start_step + profile.values.length - 1} / {profile.row_count}</p>
          <dl className="ies-kv-grid">
            {Object.entries(profile.summary).map(([key, value]) => (
              <div className="ies-kv-grid__item" key={key}>
                <dt>
                  {PROFILE_METRICS[key]?.[zh ? 0 : 1] ?? key}
                  {PROFILE_SERIES_UNIT_METRICS.has(key) && ` (${profile.unit})`}
                </dt>
                <dd>{value.toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US', { maximumSignificantDigits: 8 })}</dd>
              </div>
            ))}
          </dl>
          {profile.monthly.length ? (
            <BarChart ariaLabel={zh ? '月度分布' : 'Monthly distribution'}
              categories={profile.monthly.map((item) => item.month)}
              series={[{ key: label, label, color, values: profile.monthly.map((item) => item.value) }]}
              unit={profile.monthly_unit} />
          ) : null}
          {profile.day_profile.length ? (
            <LineChart ariaLabel={zh ? '日内平均曲线' : 'Mean daily profile'} xLabel="step" yLabel={profile.unit}
              series={[{ key: label, label, color, values: profile.day_profile }]} />
          ) : null}
        </>
      ) : null}
    </Dialog>
  )
}

// ---------------------------------------------------------------------------
// 页面主体
// ---------------------------------------------------------------------------

export function DataPage() {
  // 唯一项目 ID 来自工作台上下文(路由 /projects/:id 持有者); 无独立挂载。
  // project 为 null 时以 projectLoading/projectError 区分加载中与失败,
  // 不把 null 解读为正常项目, 不猜默认值。
  const { projectId: pid, project, projectLoading, projectError, refreshDetailed } = useWorkbench()
  const { t, locale } = useI18n()
  const zh = locale === 'zh'

  const [datasets, setDatasets] = useState<Dataset[] | null>(null)
  const [versions, setVersions] = useState<Record<number, DatasetVersion[]>>({})
  const [hideMismatchedResolution, setHideMismatchedResolution] = useState(true)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<{ kind: 'success' | 'error'; text: string } | null>(null)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [sampleOpen, setSampleOpen] = useState(false)
  const [seedOpen, setSeedOpen] = useState(false)
  const [seedDevices, setSeedDevices] = useState<LocalArtifactDto[]>([])
  const [seedLoadErr, setSeedLoadErr] = useState<string | null>(null)
  const [seedImportingKey, setSeedImportingKey] = useState<string | null>(null)
  const [versionsTarget, setVersionsTarget] = useState<Dataset | null>(null)
  const [previewTarget, setPreviewTarget] = useState<Dataset | null>(null)
  const [templateBusy, setTemplateBusy] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)

  // 仅当工作台已持有缓存项目主体（例如从系统建模页切回数据管理页）时通过 Provider
  // 重读最新草稿以同步刚保存的设备引用；首载或整页刷新由 Provider 自身加载，避免重复 GET /projects/:id。
  const hasCachedProjectOnMount = useRef(project !== null && !projectLoading && !projectError)
  useEffect(() => {
    if (hasCachedProjectOnMount.current) {
      void refreshDetailed()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid])

  useEffect(() => {
    let cancelled = false
    async function load() {
      setLoading(true)
      setLoadError(null)
      setDatasets(null)
      setVersions({})
      setVersionsTarget(null)
      try {
        const page = await listDatasets({ project_id: pid, limit: 100 })
        if (cancelled) return
        const entries = await Promise.all(
          page.items.map(async (ds) => {
            const vs = await listVersions(pid, ds.id)
            return [ds.id, vs] as const
          }),
        )
        if (cancelled) return
        setDatasets(page.items)
        setVersions(Object.fromEntries(entries))
      } catch (err) {
        if (!cancelled) setLoadError(errorMessage(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    void load()
    return () => {
      cancelled = true
    }
  }, [pid, refreshTick])

  function latestVersion(ds: Dataset): DatasetVersion | undefined {
    const vs = versions[ds.id] ?? []
    return vs.length > 0 ? vs.reduce((a, b) => (a.version_no >= b.version_no ? a : b)) : undefined
  }

  async function downloadTemplate(kind: 'device' | 'price') {
    setTemplateBusy(true)
    try {
      const blob = await downloadDatasetTemplate(proj.project_baseline.resolution, kind)
      downloadBlob(blob, 'ies_' + kind + '_template.csv')
      setNotice({ kind: 'success', text: pt('ies.data.template_downloaded') })
    } catch (err) {
      // 后端模板失败不得本地回退伪成功: 显错、不下载、不报成功, 可再点重试。
      setNotice({ kind: 'error', text: errorMessage(err) })
    } finally {
      setTemplateBusy(false)
    }
  }

  if (projectLoading) {
    return (
      <div className="ies-page-placeholder" role="status">
        <Spinner size="lg" />
      </div>
    )
  }

  if (projectError) {
    return (
      <div className="ies-page-placeholder">
        <Alert variant="error" title={t('ies.common.load_failed', { reason: projectError })} />
        <Button variant="secondary" onClick={() => void refreshDetailed()}>
          {t('ies.common.retry')}
        </Button>
      </div>
    )
  }

  const proj = project as Project
  const effectiveUsage = proj.draft?.dataset_usage
  const projectResolution = proj.project_baseline.resolution
  const isDatasetMismatched = (ds: Dataset): boolean => {
    const v = latestVersion(ds)
    return Boolean(v?.resolution && projectResolution && v.resolution !== projectResolution)
  }
  const allDatasets = datasets ?? []
  const mismatchedCount = allDatasets.filter(isDatasetMismatched).length
  const visibleDatasets = hideMismatchedResolution
    ? allDatasets.filter((ds) => !isDatasetMismatched(ds))
    : allDatasets

  if (loading && !datasets) {
    return (
      <div className="ies-page-placeholder">
        <Spinner size="lg" />
      </div>
    )
  }

  if (loadError && !datasets) {
    return (
      <div className="ies-page-placeholder">
        <Alert variant="error" title={t('ies.common.load_failed', { reason: loadError })} />
        <Button variant="secondary" onClick={() => setRefreshTick((x) => x + 1)}>
          {t('ies.common.retry')}
        </Button>
      </div>
    )
  }

  return (
    <div className="ies-stack">
      <div className="ies-page-header">
        <div>
          <h2 className="ies-page-title">{t('ies.data.title')}</h2>
          <p className="ies-page-subtitle">
            {pt('ies.data.resolution')} · <span className="ies-mono">{proj.project_baseline.resolution}</span>
          </p>
        </div>
        <div className="ies-flex ies-flex--wrap">
          <Button variant="secondary" size="sm" icon="download" loading={templateBusy} onClick={() => void downloadTemplate('device')}>
            {pt('ies.data.step_file_mode')} · {t('ies.data.template')}
          </Button>
          <Button variant="secondary" size="sm" icon="download" loading={templateBusy} onClick={() => void downloadTemplate('price')}>
            {pt('ies.data.price_file_mode')} · {t('ies.data.template')}
          </Button>
          <Button variant="secondary" size="sm" icon="plus" onClick={() => setSampleOpen(true)}>
            {pt('ies.data.sample_generate')}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              setSeedOpen(true)
              setSeedLoadErr(null)
              void listEcosystemArtifacts({ kind: 'device_model' })
                .then((list) =>
                  setSeedDevices(
                    list.filter(
                      (a) =>
                        a.approval_status === 'approved'
                        && a.install_status === 'ready'
                        && Array.isArray(a.metadata?.seed_datasets)
                        && a.metadata.seed_datasets.length > 0,
                    ),
                  ),
                )
                .catch((err) => setSeedLoadErr(errorMessage(err)))
            }}
          >
            {pt('ies.data.import_from_device')}
          </Button>
          <Button variant="primary" size="md" icon="upload" onClick={() => setUploadOpen(true)}>
            {t('ies.data.upload')}
          </Button>
        </div>
      </div>

      {notice ? (
        <Alert variant={notice.kind} closable onClose={() => setNotice(null)}>
          {notice.text}
        </Alert>
      ) : null}

      <Card
        title={t('ies.data.dataset')}
        flush
        actions={
          <div className="ies-flex ies-flex--wrap" style={{ alignItems: 'center', gap: 'var(--ies-space-3)' }}>
            <Checkbox
              id="data-hide-mismatched-res"
              checked={hideMismatchedResolution}
              onChange={(e) => setHideMismatchedResolution(e.target.checked)}
              label={
                zh
                  ? `隐藏分辨率不匹配的数据${mismatchedCount > 0 ? `（${mismatchedCount}）` : ''}`
                  : `Hide resolution-mismatched data${mismatchedCount > 0 ? ` (${mismatchedCount})` : ''}`
              }
            />
            <Badge label={String(visibleDatasets.length)} variant="neutral" />
          </div>
        }
      >
        {datasets && datasets.length === 0 ? (
          <EmptyState
            icon="upload"
            title={t('ies.common.no_data')}
            action={
              <Button variant="primary" icon="upload" onClick={() => setUploadOpen(true)}>
                {t('ies.data.upload')}
              </Button>
            }
          />
        ) : visibleDatasets.length === 0 && mismatchedCount > 0 ? (
          <EmptyState
            icon="info"
            title={
              zh
                ? `当前隐藏了 ${mismatchedCount} 项分辨率不匹配的数据（项目分辨率：${projectResolution}）`
                : `${mismatchedCount} dataset(s) hidden due to resolution mismatch (project: ${projectResolution})`
            }
            action={
              <Button variant="secondary" onClick={() => setHideMismatchedResolution(false)}>
                {zh ? '显示全部数据' : 'Show all datasets'}
              </Button>
            }
          />
        ) : (
          <Table>
            <THead>
              <TR>
                <TH>{t('ies.common.name')}</TH>
                <TH>{t('ies.data.version')}</TH>
                <TH>{pt('ies.data.quality')}</TH>
                <TH>{pt('ies.data.provenance_source')}</TH>
                <TH>{pt('ies.data.license')}</TH>
                <TH>{pt('ies.data.usage')}</TH>
                <TH className="ies-th-right">{t('ies.common.actions')}</TH>
              </TR>
            </THead>
            <TBody>
              {visibleDatasets.map((ds) => {
                const v = latestVersion(ds)
                const usageRefs = datasetUsageRefs(effectiveUsage, versions[ds.id] ?? [])
                const mismatched = isDatasetMismatched(ds)
                return (
                  <TR key={ds.id}>
                    <TD>
                      <div style={{ fontWeight: 600 }}>{ds.name}</div>
                      <span className="ies-mono">#{ds.id}</span>
                    </TD>
                    <TD>
                      {v ? (
                        <div className="ies-flex" style={{ flexWrap: 'wrap', alignItems: 'center' }}>
                          <Badge label={`v${v.version_no}`} variant="primary" size="sm" />
                          <span className="ies-mono">
                            {v.resolution}
                          </span>
                          {mismatched ? (
                            <Badge
                              label={zh ? `分辨率不匹配（需 ${projectResolution}）` : `Mismatch (need ${projectResolution})`}
                              variant="warning"
                              icon="warning"
                              size="sm"
                            />
                          ) : null}
                        </div>
                      ) : (
                        <Badge label={pt('ies.data.no_versions')} variant="neutral" size="sm" />
                      )}
                    </TD>
                    <TD>
                      <QualityBadge version={v} />
                    </TD>
                    <TD>
                      <div className="ies-stack" style={{ gap: '4px' }}>
                        {isPrototypeSeedProvenance(v?.provenance ?? null) ? (
                          <div>
                            <Badge label={pt('ies.data.seed_badge')} variant="warning" size="sm" />
                          </div>
                        ) : null}
                        <span>{provenanceSummary(v?.provenance ?? null, zh)}</span>
                      </div>
                    </TD>
                    <TD>{v?.license ?? '—'}</TD>
                    <TD>
                      <UsageCell refs={usageRefs} />
                    </TD>
                    <TD align="right" className="ies-col-nowrap">
                      <div className="ies-table__actions">
                        <Button variant="secondary" size="sm" onClick={() => setVersionsTarget(ds)}>
                          {t('ies.data.versions')}
                        </Button>
                        <Button variant="secondary" size="sm" onClick={() => setPreviewTarget(ds)}>
                          {t('ies.data.sample')}
                        </Button>
                      </div>
                    </TD>
                  </TR>
                )
              })}
            </TBody>
          </Table>
        )}
      </Card>

      <UploadDialog
        projectId={pid}
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        onUploaded={() => setRefreshTick((x) => x + 1)}
      />
      <SampleDialog
        projectId={pid}
        projectResolution={proj.project_baseline.resolution}
        open={sampleOpen}
        onClose={() => setSampleOpen(false)}
        onUploaded={() => setRefreshTick((x) => x + 1)}
      />
      <VersionsDialog
        dataset={versionsTarget}
        versions={versionsTarget ? versions[versionsTarget.id] ?? [] : []}
        usage={effectiveUsage}
        open={versionsTarget !== null}
        onClose={() => setVersionsTarget(null)}
      />
      {previewTarget && pid !== undefined ? (
        <PreviewDialog key={previewTarget.id} dataset={previewTarget} versions={versions[previewTarget.id] ?? []}
          projectId={pid} onClose={() => setPreviewTarget(null)} />
      ) : null}

      <Dialog
        open={seedOpen}
        onClose={() => setSeedOpen(false)}
        title={pt('ies.data.import_from_device')}
        size="md"
      >
        <div className="ies-stack">
          {seedLoadErr ? <Alert variant="error" title={seedLoadErr} /> : null}
          {seedDevices.length === 0 ? (
            <EmptyState icon="info" title={zh ? '暂无包含示例数据的已就绪设备包' : 'No ready device packages with seed datasets'} />
          ) : (
            <div className="ies-stack--sm" style={{ maxHeight: '380px', overflowY: 'auto' }}>
              {seedDevices.map((art) => {
                const name = zh
                  ? art.metadata?.names?.['zh-CN'] || art.stable_id
                  : art.metadata?.names?.['en-US'] || art.stable_id
                const seeds = art.metadata?.seed_datasets ?? []
                return (
                  <div key={art.id} className="ies-subblock">
                    <div style={{ fontWeight: 600 }}>{`${name} (${art.stable_id} · r${art.version})`}</div>
                    {seeds.map((ds) => {
                      const key = `${art.id}:${ds.path}`
                      return (
                        <div key={key} className="ies-flex" style={{ justifyContent: 'space-between', marginTop: '6px', gap: '8px' }}>
                          <span className="ies-mono" style={{ fontSize: '0.8rem' }}>
                            {`${ds.path} · ${ds.kind ?? '—'} · ${ds.resolution ?? '—'}`}
                          </span>
                          <Button
                            size="sm"
                            variant="secondary"
                            loading={seedImportingKey === key}
                            disabled={seedImportingKey !== null}
                            onClick={async () => {
                              setSeedImportingKey(key)
                              setSeedLoadErr(null)
                              try {
                                await importProjectSeedDataset(pid, {
                                  artifact_id: art.id,
                                  seed_path: ds.path,
                                })
                                setNotice({
                                  kind: 'success',
                                  text: zh ? `已导入设备包示例数据：${ds.path}` : `Imported seed dataset: ${ds.path}`,
                                })
                                setSeedOpen(false)
                                setRefreshTick((x) => x + 1)
                              } catch (err) {
                                setSeedLoadErr(errorMessage(err))
                              } finally {
                                setSeedImportingKey(null)
                              }
                            }}
                          >
                            {zh ? '导入到项目' : 'Import'}
                          </Button>
                        </div>
                      )
                    })}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </Dialog>
    </div>
  )
}

export default DataPage
