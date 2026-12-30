/** 可复用数据集上传对话框（供数据管理页与系统建模快速入口共用）。 */

import { useEffect, useRef, useState } from 'react'

import { DiagnosticsList } from '../../components/DiagnosticsList'
import {
  Alert,
  Badge,
  Button,
  Dialog,
  FileInput,
  FormField,
  Input,
} from '../../components/ui'
import { errorMessage, useI18n } from '../../i18n'
import { pt } from '../../i18n/pageMessages'
import { formatPercent } from '../../lib/format'
import type { DatasetVersion, Diagnostic } from '../../types'
import { uploadDataset } from './api'
import { readAndDecideHead } from './uploadHeadScan'

export { readAndDecideHead }

export interface UploadOutcome {
  version: DatasetVersion
  diagnostics: Diagnostic[]
}

export function runUpload(opts: {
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
    resolution: opts.resolution,
    license: opts.license || undefined,
    conversion_note: opts.conversionNote.trim() || undefined,
    file: opts.file,
  }).then((version) => ({ version, diagnostics: version.diagnostics ?? [] }))
}

/** 上传结果面板:质量报告摘要 + 阻断/警告诊断 + 引用状态。 */
export function UploadResultPanel({ result }: { result: UploadOutcome }) {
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
      <div className="ies-flex" style={{ flexWrap: 'wrap', margin: 'var(--ies-space-2) 0' }}>
        <span className="ies-form-message">
          {pt('ies.data.missing_rate')}: {q ? formatPercent(q.missing_rate) : '—'}
        </span>
        <span className="ies-form-message">
          {pt('ies.data.outlier_rate')}: {q ? formatPercent(q.outlier_rate) : '—'}
        </span>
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

export interface DatasetUploadDialogProps {
  projectId?: number
  open: boolean
  title?: string
  onClose: () => void
  onUploaded: () => void
}

export type UploadDialogProps = DatasetUploadDialogProps

export function DatasetUploadDialog({
  projectId,
  open,
  title,
  onClose,
  onUploaded,
}: DatasetUploadDialogProps) {
  const { t, locale } = useI18n()
  const [name, setName] = useState('')
  const [conversionNote, setConversionNote] = useState('')
  const [license, setLicense] = useState('')
  const [description, setDescription] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [schemaMode, setSchemaMode] = useState<'generic' | 'device-data' | 'epw'>('generic')
  const [fileResolution, setFileResolution] = useState<string | null>(null)
  const [epwStationSummary, setEpwStationSummary] = useState<string | null>(null)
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
    setEpwStationSummary(null)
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
    setEpwStationSummary(null)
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
        if (decision.mode === 'device-data' || decision.mode === 'epw') {
          setSchemaMode(decision.mode)
          setFileResolution(decision.resolution)
          setEpwStationSummary(decision.stationSummary ?? null)
          if (decision.mode === 'epw' && !decision.resolution) {
            setError(
              locale === 'zh'
                ? 'EPW 文件 DATA PERIODS 每小时记录数不受支持（仅支持 1h / 30min / 15min）。'
                : 'Unsupported EPW records-per-hour in DATA PERIODS (only 1h / 30min / 15min supported).',
            )
          }
        } else {
          setError(
            locale === 'zh'
              ? '请选择带文件头的 ies.device-data CSV 或标准 .epw 气象文件。'
              : 'Select an ies.device-data CSV with schema metadata or a standard .epw weather file.',
          )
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

  function handleDialogClose() {
    if (result) {
      onUploaded()
    }
    onClose()
  }

  return (
    <Dialog
      open={open}
      onClose={handleDialogClose}
      title={title ?? t('ies.data.upload')}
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
            <Button
              variant="primary"
              loading={busy || scanning}
              onClick={() => void submit()}
              disabled={busy || !fileResolution || scanning || headUnreadable}
            >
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
          {schemaMode === 'epw' && fileResolution ? (
            <Alert
              variant="info"
              title={
                locale === 'zh'
                  ? 'EPW 气象文件前置转换模式'
                  : 'EPW Weather Pre-conversion Mode'
              }
            >
              {locale === 'zh'
                ? `将在上传入口自动对齐当地标准时为无时区连续 step，并提取站点/测风高度/辐照口径写入 # note.*，物化为标准 ies.device-data (data_raw) CSV${epwStationSummary ? `（站点：${epwStationSummary}）` : ''}。`
                : `Will align EPW local standard time to timezone-free continuous step, extract station/anemometer/irradiance metadata into # note.*, and materialize standard ies.device-data (data_raw) CSV${epwStationSummary ? ` (${epwStationSummary})` : ''}.`}
            </Alert>
          ) : null}
          <FormField
            label={pt('ies.data.file')}
            required
            htmlFor="dset-file"
            hint={
              locale === 'zh'
                ? '支持带标准元数据头的 ies.device-data CSV 或标准 EnergyPlus .epw 气象文件（上传入口自动前置转换为 data_raw CSV）。'
                : 'Supports ies.device-data CSV with schema header or EnergyPlus .epw weather files (auto pre-converted to data_raw CSV on upload).'
            }
          >
            <FileInput
              id="dset-file"
              accept=".csv,text/csv,.epw"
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
