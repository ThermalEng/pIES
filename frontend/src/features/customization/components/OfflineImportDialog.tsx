/**
 * 统一离线包导入弹窗（支持从 pIES Market 静态站或离线渠道获取的 .device.zip / .device.yaml / .algorithm.zip）。
 *
 * 自动识别 ZIP 根目录清单（plugin.yaml vs *.device.yaml）与后缀，直传对应后端入库端点，
 * 并显式标记 source_origin = 'offline_import'。
 */

import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'

import {
  Alert,
  Badge,
  Button,
  Dialog,
  FileInput,
  FormField,
  Input,
  Select,
} from '../../../components/ui'
import { errorMessage, useI18n } from '../../../i18n'
import { pt } from '../../../i18n/pageMessages'
import {
  diagnosticsFromApiError,
  importDevicePackage,
  uploadPluginZip,
} from '../api'
import type { LocalArtifactDto, ModelDiagnosticDto } from '../contracts'
import { detectOfflinePackageType } from '../devicePackageZip'

export type OfflinePackageKind = 'device_model' | 'plugin'

export interface OfflineImportDialogProps {
  open: boolean
  onClose: () => void
  defaultKind?: OfflinePackageKind
  requiresApproval?: boolean
  isAdmin?: boolean
  onImported: (created: LocalArtifactDto) => Promise<void> | void
  renderDiagnostics: (diagnostics: ModelDiagnosticDto[]) => ReactNode
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(2)} MB`
}

export function OfflineImportDialog({
  open,
  onClose,
  defaultKind = 'device_model',
  requiresApproval = false,
  isAdmin = false,
  onImported,
  renderDiagnostics,
}: OfflineImportDialogProps) {
  const { locale } = useI18n()
  const zh = locale === 'zh'

  const [file, setFile] = useState<File | null>(null)
  const [packageKind, setPackageKind] = useState<OfflinePackageKind>(defaultKind)
  const [detectedKind, setDetectedKind] = useState<OfflinePackageKind | 'unknown' | null>(null)
  const [revisionInput, setRevisionInput] = useState('1')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [diagnostics, setDiagnostics] = useState<ModelDiagnosticDto[]>([])

  useEffect(() => {
    if (!open) return
    setFile(null)
    setPackageKind(defaultKind)
    setDetectedKind(null)
    setRevisionInput('1')
    setBusy(false)
    setError(null)
    setDiagnostics([])
  }, [open, defaultKind])

  const isBareYaml = Boolean(
    file && (file.name.toLowerCase().endsWith('.yaml') || file.name.toLowerCase().endsWith('.yml')),
  )

  const handleFileChange = async (picked: File | null) => {
    setFile(picked)
    setError(null)
    setDiagnostics([])
    if (!picked) {
      setDetectedKind(null)
      return
    }
    const detected = await detectOfflinePackageType(picked)
    if (detected) {
      setPackageKind(detected)
      setDetectedKind(detected)
    } else {
      setDetectedKind('unknown')
    }
  }

  const handleSubmit = async () => {
    if (!file) return
    setBusy(true)
    setError(null)
    setDiagnostics([])
    try {
      let created: LocalArtifactDto
      if (packageKind === 'device_model') {
        let rev: number | undefined
        if (isBareYaml) {
          const parsed = Number.parseInt(revisionInput.trim(), 10)
          if (!Number.isInteger(parsed) || parsed < 1) {
            setError(pt('ies.eco.offline_import_invalid_rev'))
            setBusy(false)
            return
          }
          rev = parsed
        }
        created = await importDevicePackage({
          file,
          revision: rev,
          source_origin: 'offline_import',
        })
      } else {
        created = await uploadPluginZip({
          file,
          source_origin: 'offline_import',
        })
      }
      await onImported(created)
      onClose()
    } catch (err) {
      const diags = diagnosticsFromApiError(err)
      if (diags.length > 0) setDiagnostics(diags)
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!busy) onClose()
      }}
      title={pt('ies.eco.offline_import_title')}
      size="md"
      footer={
        <div className="ies-flex" style={{ gap: '8px' }}>
          <Button variant="secondary" size="sm" disabled={busy} onClick={onClose}>
            {pt('ies.custom.back')}
          </Button>
          <Button
            variant="primary"
            size="sm"
            loading={busy}
            disabled={busy || !file}
            data-testid="eco-offline-import-submit"
            onClick={() => void handleSubmit()}
          >
            {pt('ies.eco.offline_import_submit')}
          </Button>
        </div>
      }
    >
      <div className="ies-stack">
        <p className="ies-text-secondary" style={{ margin: 0 }}>
          {pt('ies.eco.offline_import_desc')}
        </p>

        {requiresApproval && !isAdmin ? (
          <Alert variant="info" title={pt('ies.eco.offline_import_approval_notice')} />
        ) : null}

        {error ? (
          <Alert variant="error" title={error} closable onClose={() => setError(null)}>
            {diagnostics.length > 0 ? renderDiagnostics(diagnostics) : null}
          </Alert>
        ) : null}

        <FormField
          label={pt('ies.eco.offline_import_file_label')}
          htmlFor="ies-eco-offline-file"
          hint={pt('ies.eco.offline_import_file_hint')}
        >
          <FileInput
            id="ies-eco-offline-file"
            accept=".zip,.yaml,.yml"
            disabled={busy}
            fileName={file ? `${file.name} (${formatBytes(file.size)})` : null}
            onChange={(e) => {
              void handleFileChange(e.target.files?.[0] ?? null)
            }}
          />
        </FormField>

        {detectedKind ? (
          <div className="ies-flex" style={{ gap: '8px', alignItems: 'center' }}>
            {detectedKind === 'device_model' ? (
              <Badge variant="info" size="sm" icon="check" label={pt('ies.eco.offline_import_detected_device')} />
            ) : detectedKind === 'plugin' ? (
              <Badge variant="info" size="sm" icon="check" label={pt('ies.eco.offline_import_detected_plugin')} />
            ) : (
              <Badge variant="warning" size="sm" icon="warning" label={pt('ies.eco.offline_import_detected_unknown')} />
            )}
          </div>
        ) : null}

        <FormField
          label={pt('ies.eco.offline_import_kind_label')}
          htmlFor="ies-eco-offline-kind"
        >
          <Select
            id="ies-eco-offline-kind"
            value={packageKind}
            disabled={busy || isBareYaml}
            onChange={(e) => setPackageKind(e.target.value as OfflinePackageKind)}
          >
            <option value="device_model">{pt('ies.eco.offline_import_kind_device')}</option>
            <option value="plugin">{pt('ies.eco.offline_import_kind_plugin')}</option>
          </Select>
        </FormField>

        {packageKind === 'device_model' && isBareYaml ? (
          <FormField
            label={pt('ies.eco.offline_import_revision_label')}
            htmlFor="ies-eco-offline-revision"
            hint={zh ? '单文件 .device.yaml 未包含 meta.yaml，可手动指定正整数修订号（默认 r1）。' : 'Standalone .device.yaml has no meta.yaml; specify a positive integer revision (default 1).'}
          >
            <Input
              id="ies-eco-offline-revision"
              type="number"
              min={1}
              step={1}
              disabled={busy}
              value={revisionInput}
              onChange={(e) => setRevisionInput(e.target.value)}
            />
          </FormField>
        ) : null}
      </div>
    </Dialog>
  )
}
