/**
 * 极简公共市场投稿弹窗（打包与投稿彻底解耦）：
 * - 不重复编辑设备包内部字段（无 artifact_id / publisher / README 重复大表单）；
 * - 预览当前工作台或上传的 .device.zip / .algorithm.zip 包内容；
 * - 若设备原型仍处于 user.* / ies.* 命名空间，引导一键生成公开发布命名空间的新包；
 * - 完成邮箱公开同意 + OTP 校验后直接提交。
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Dialog,
  FileInput,
  FormField,
  Input,
  Select,
} from '../../../components/ui'
import { errorMessage, useI18n } from '../../../i18n'
import { pt } from '../../../i18n/pageMessages'
import {
  requestMarketSubmitOtp,
  submitMarketArtifact,
  verifyMarketSubmitOtp,
} from '../api'
import type { ArtifactKindDto, MarketSubmitResponseDto } from '../contracts'
import {
  buildDevicePackageZip,
  extractDeviceIdentityFromYaml,
  readDevicePackageZip,
  rewritePackageForPublicRelease,
} from '../devicePackageZip'
import type { DevicePackageDraft } from '../devicePackageZip'

export interface MarketSubmitDialogProps {
  open: boolean
  onClose: () => void
  initialSource: 'workbench' | 'upload'
  initialUploadKind?: ArtifactKindDto
  workbenchDraft: DevicePackageDraft
}

type SubmitSource = 'workbench' | 'upload'

const ARTIFACT_KINDS: readonly ArtifactKindDto[] = [
  'device_model',
  'data_generator',
  'generator',
  'solver',
  'evaluator',
  'algorithm',
]

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(2)} MB`
}

export function MarketSubmitDialog({
  open,
  onClose,
  initialSource,
  initialUploadKind = 'device_model',
  workbenchDraft,
}: MarketSubmitDialogProps) {
  const { locale } = useI18n()
  const zh = locale === 'zh'

  const [source, setSource] = useState<SubmitSource>(initialSource)
  const [uploadKind, setUploadKind] = useState<ArtifactKindDto>(initialUploadKind)
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [uploadPreview, setUploadPreview] = useState<{
    id: string
    revision: number
    license: string
    description: string
    dataCount: number
    mediaCount: number
    hasReadme: boolean
  } | null>(null)
  const [uploadParseErr, setUploadParseErr] = useState<string | null>(null)

  // 公开发布命名空间重命名（仅当工作台设备为 user.* / ies.* 时激活）
  const [releasePublisher, setReleasePublisher] = useState('')
  const [releaseSlug, setReleaseSlug] = useState('')
  const [releaseLicense, setReleaseLicense] = useState('')
  const [releaseDesc, setReleaseDesc] = useState('')

  // OTP 与投稿状态
  const [submitEmail, setSubmitEmail] = useState('')
  const [publicEmailConsent, setPublicEmailConsent] = useState(false)
  const [challengeToken, setChallengeToken] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [submissionToken, setSubmissionToken] = useState('')
  const [verifiedEmail, setVerifiedEmail] = useState('')
  const submitAuthSeqRef = useRef(0)
  const [subBusy, setSubBusy] = useState(false)
  const [subError, setSubError] = useState<string | null>(null)
  const [subResult, setSubResult] = useState<MarketSubmitResponseDto | null>(null)

  const wbIdentity = useMemo(
    () => extractDeviceIdentityFromYaml(workbenchDraft.yamlText),
    [workbenchDraft.yamlText],
  )
  const wbNeedsPublicRewrite =
    wbIdentity.deviceId.startsWith('user.') || wbIdentity.deviceId.startsWith('ies.')

  useEffect(() => {
    if (!open) return
    setSource(initialSource)
    setUploadKind(initialUploadKind)
    setPublicEmailConsent(false)
    submitAuthSeqRef.current += 1
    setSubBusy(false)
    setChallengeToken('')
    setOtpCode('')
    setSubmissionToken('')
    setVerifiedEmail('')
    setUploadFile(null)
    setUploadPreview(null)
    setUploadParseErr(null)
    setSubError(null)
    setSubResult(null)

    const segs = wbIdentity.deviceId.split('.')
    setReleasePublisher('')
    setReleaseSlug(segs[segs.length - 1] || 'custom_device')
    setReleaseLicense(workbenchDraft.meta.license || 'MPL-2.0')
    setReleaseDesc(workbenchDraft.meta.description || '')
  }, [open, initialSource, initialUploadKind, wbIdentity.deviceId, workbenchDraft.meta.license, workbenchDraft.meta.description])

  const clearSubmitAuth = () => {
    submitAuthSeqRef.current += 1
    setSubBusy(false)
    setChallengeToken('')
    setOtpCode('')
    setSubmissionToken('')
    setVerifiedEmail('')
  }

  const handleSubmitEmailChange = (nextEmail: string) => {
    setSubmitEmail(nextEmail)
    setPublicEmailConsent(false)
    clearSubmitAuth()
    setSubResult(null)
    setSubError(null)
  }

  const handlePublicEmailConsentChange = (checked: boolean) => {
    setPublicEmailConsent(checked)
    if (!checked) {
      clearSubmitAuth()
      setSubResult(null)
    }
  }

  const isSubmitTokenValidForCurrentEmail = Boolean(
    submissionToken && publicEmailConsent && verifiedEmail && verifiedEmail === submitEmail.trim(),
  )

  const handleRequestOtp = async () => {
    const email = submitEmail.trim()
    if (!email || !publicEmailConsent) return
    const seq = submitAuthSeqRef.current
    setSubBusy(true)
    setSubError(null)
    try {
      const res = await requestMarketSubmitOtp(email, publicEmailConsent)
      if (submitAuthSeqRef.current !== seq) return
      setChallengeToken(res.challenge_token)
    } catch (err) {
      if (submitAuthSeqRef.current !== seq) return
      setSubError(errorMessage(err))
    } finally {
      if (submitAuthSeqRef.current === seq) {
        setSubBusy(false)
      }
    }
  }

  const handleVerifyOtp = async () => {
    const email = submitEmail.trim()
    if (!email || !publicEmailConsent || !otpCode.trim() || !challengeToken) return
    const seq = submitAuthSeqRef.current
    setSubBusy(true)
    setSubError(null)
    try {
      const res = await verifyMarketSubmitOtp({
        email,
        otp_code: otpCode.trim(),
        challenge_token: challengeToken,
      })
      if (submitAuthSeqRef.current !== seq) return
      setSubmissionToken(res.submission_token)
      setVerifiedEmail(email)
    } catch (err) {
      if (submitAuthSeqRef.current !== seq) return
      setSubError(errorMessage(err))
    } finally {
      if (submitAuthSeqRef.current === seq) {
        setSubBusy(false)
      }
    }
  }

  // 计算当前工作台待投稿包与预览（仅在弹窗打开且处于工作台模式时按需打包）
  const effectiveWorkbenchPack = useMemo(() => {
    if (!open || source !== 'workbench') return null
    const targetDraft = wbNeedsPublicRewrite && releasePublisher.trim() && releaseSlug.trim()
      ? rewritePackageForPublicRelease(workbenchDraft, {
          publisher: releasePublisher.trim(),
          slug: releaseSlug.trim(),
          revision: workbenchDraft.meta.revision,
          license: releaseLicense.trim() || workbenchDraft.meta.license || 'MPL-2.0',
          description: releaseDesc.trim() || workbenchDraft.meta.description,
        })
      : workbenchDraft
    const packed = buildDevicePackageZip(targetDraft)
    return { targetDraft, packed }
  }, [open, source, workbenchDraft, wbNeedsPublicRewrite, releasePublisher, releaseSlug, releaseLicense, releaseDesc])

  const workbenchReadyToSubmit = !wbNeedsPublicRewrite || (
    /^[a-z0-9][a-z0-9_-]{0,63}$/.test(releasePublisher.trim())
    && /^[a-z0-9][a-z0-9_-]{0,63}$/.test(releaseSlug.trim())
  )

  const handlePickUploadFile = async (file: File | null) => {
    setUploadFile(file)
    setUploadPreview(null)
    setUploadParseErr(null)
    if (!file) return
    if (uploadKind === 'device_model' && file.name.toLowerCase().endsWith('.zip')) {
      try {
        const parsed = await readDevicePackageZip(await file.arrayBuffer())
        const ident = extractDeviceIdentityFromYaml(parsed.yamlText)
        setUploadPreview({
          id: ident.deviceId || '—',
          revision: parsed.meta.revision,
          license: parsed.meta.license || 'MPL-2.0',
          description: parsed.meta.description || '',
          dataCount: parsed.dataFiles.length,
          mediaCount: parsed.mediaFiles.length,
          hasReadme: Boolean(parsed.docs.readmeEn.trim() || parsed.docs.readmeZh.trim()),
        })
      } catch (err) {
        setUploadParseErr(errorMessage(err))
      }
    }
  }

  const handleSubmitPr = async () => {
    if (!isSubmitTokenValidForCurrentEmail) return
    let targetFile: File | null = null
    let targetKind: ArtifactKindDto = 'device_model'

    if (source === 'workbench') {
      if (!workbenchReadyToSubmit || !effectiveWorkbenchPack) {
        setSubError(
          zh
            ? '请先填写合法的公共发布者前缀与设备 slug，生成公开发布包'
            : 'Provide a valid public publisher and slug to rewrite namespace before submitting.',
        )
        return
      }
      const bytes = effectiveWorkbenchPack.packed.zipBytes
      const copy = new Uint8Array(bytes.byteLength)
      copy.set(bytes)
      targetFile = new File([copy], effectiveWorkbenchPack.packed.filename, { type: 'application/zip' })
      targetKind = 'device_model'
    } else {
      if (!uploadFile) return
      targetFile = uploadFile
      targetKind = uploadKind
    }

    const seq = submitAuthSeqRef.current
    setSubBusy(true)
    setSubError(null)
    setSubResult(null)
    try {
      const res = await submitMarketArtifact({
        submission_token: submissionToken,
        kind: targetKind,
        file: targetFile,
      })
      if (submitAuthSeqRef.current !== seq) return
      setSubResult(res)
    } catch (err) {
      if (submitAuthSeqRef.current !== seq) return
      setSubError(errorMessage(err))
    } finally {
      if (submitAuthSeqRef.current === seq) {
        setSubBusy(false)
      }
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={pt('ies.eco.submit_modal_title')}
      size="lg"
    >
      <div className="ies-stack">
        {subError ? <Alert variant="error" title={subError} /> : null}
        {subResult ? (
          <Alert
            variant="success"
            title={
              subResult.updated
                ? pt('ies.eco.submit_pr_updated', { pr: subResult.pr_number })
                : pt('ies.eco.submit_pr_ok', { pr: subResult.pr_number })
            }
          >
            <div>
              {subResult.duplicate ? <span>{pt('ies.eco.submit_duplicate')} · </span> : null}
              <a href={subResult.pr_url} target="_blank" rel="noopener noreferrer">
                {subResult.pr_url}
              </a>
            </div>
          </Alert>
        ) : null}

        {/* 包来源切换与包预览 */}
        <Card
          title={pt('ies.eco.pkg_preview')}
          actions={
            <div className="ies-segmented">
              <button
                type="button"
                className={`ies-segmented__btn${source === 'workbench' ? ' is-active' : ''}`}
                onClick={() => setSource('workbench')}
              >
                {zh ? '当前设备包工作台' : 'Current Workbench Package'}
              </button>
              <button
                type="button"
                className={`ies-segmented__btn${source === 'upload' ? ' is-active' : ''}`}
                onClick={() => setSource('upload')}
              >
                {zh ? '上传已有 ZIP 包' : 'Upload Existing ZIP'}
              </button>
            </div>
          }
        >
          {source === 'workbench' ? (
            <div className="ies-stack">
              {wbNeedsPublicRewrite ? (
                <Alert
                  variant="info"
                  title={pt('ies.eco.pkg_public_release')}
                >
                  <p style={{ margin: '0 0 8px', fontSize: '0.85rem' }}>
                    {zh
                      ? `当前包 ID 为 ${wbIdentity.deviceId}，公共市场不接受个人/保留命名空间。请填写您的公共发布者命名空间生成公开发布包（不改动原工作台草稿）：`
                      : `Current ID ${wbIdentity.deviceId} uses a personal/reserved namespace. Enter a public publisher prefix to generate a release package:`}
                  </p>
                  <div className="ies-form-grid">
                    <FormField label={zh ? '公共发布者 (publisher)' : 'Public Publisher'} htmlFor="sub-release-publisher">
                      <Input
                        id="sub-release-publisher"
                        value={releasePublisher}
                        placeholder="acme"
                        onChange={(e) => setReleasePublisher(e.target.value)}
                      />
                    </FormField>
                    <FormField label={zh ? '设备标识 (slug)' : 'Device Slug'} htmlFor="sub-release-slug">
                      <Input
                        id="sub-release-slug"
                        value={releaseSlug}
                        placeholder="heat_pump"
                        onChange={(e) => setReleaseSlug(e.target.value)}
                      />
                    </FormField>
                    <FormField label={zh ? '许可证 (license)' : 'License'} htmlFor="sub-release-license">
                      <Input
                        id="sub-release-license"
                        value={releaseLicense}
                        onChange={(e) => setReleaseLicense(e.target.value)}
                      />
                    </FormField>
                    <FormField label={zh ? '工程简介' : 'Description'} htmlFor="sub-release-desc">
                      <Input
                        id="sub-release-desc"
                        value={releaseDesc}
                        onChange={(e) => setReleaseDesc(e.target.value)}
                      />
                    </FormField>
                  </div>
                </Alert>
              ) : null}

              {effectiveWorkbenchPack ? (
                <div className="ies-subblock">
                  <div className="ies-flex ies-flex--wrap" style={{ gap: '8px', alignItems: 'center' }}>
                    <Badge variant="primary" size="sm" label={effectiveWorkbenchPack.packed.deviceId} />
                    <Badge variant="neutral" size="sm" label={`r${effectiveWorkbenchPack.packed.revision}`} />
                    <Badge variant="neutral" size="sm" label={effectiveWorkbenchPack.targetDraft.meta.license || 'MPL-2.0'} />
                    <span className="ies-text-note">
                      {`${effectiveWorkbenchPack.packed.filename} · ${formatBytes(effectiveWorkbenchPack.packed.zipBytes.length)}`}
                    </span>
                  </div>
                  <div className="ies-custom-card__meta" style={{ marginTop: '6px' }}>
                    <span>{`${zh ? '数据序列' : 'Data CSV'}: ${effectiveWorkbenchPack.targetDraft.dataFiles.length}`}</span>
                    <span>{`${zh ? '配图' : 'Media'}: ${effectiveWorkbenchPack.targetDraft.mediaFiles.length}`}</span>
                    <span>
                      {`${zh ? '说明文档' : 'Docs'}: ${
                        effectiveWorkbenchPack.targetDraft.docs.readmeEn || effectiveWorkbenchPack.targetDraft.docs.readmeZh
                          ? (zh ? '已包含' : 'Included')
                          : (zh ? '网关将按简介自动生成' : 'Auto-generated')
                      }`}
                    </span>
                    {effectiveWorkbenchPack.targetDraft.meta.description ? (
                      <span>{effectiveWorkbenchPack.targetDraft.meta.description}</span>
                    ) : null}
                  </div>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="ies-stack">
              <div className="ies-form-grid">
                <FormField label={pt('ies.eco.col_kind')} htmlFor="sub-kind">
                  <Select
                    id="sub-kind"
                    value={uploadKind}
                    onChange={(e) => {
                      setUploadKind(e.target.value as ArtifactKindDto)
                      setUploadPreview(null)
                      setUploadParseErr(null)
                    }}
                  >
                    {ARTIFACT_KINDS.map((k) => (
                      <option key={k} value={k}>{k}</option>
                    ))}
                  </Select>
                </FormField>
                <FormField
                  label={uploadKind === 'device_model' ? '.device.zip' : '.algorithm.zip'}
                  htmlFor="sub-file"
                >
                  <FileInput
                    id="sub-file"
                    accept=".zip,.yaml,.yml"
                    fileName={uploadFile?.name ?? null}
                    onChange={(e) => void handlePickUploadFile(e.target.files?.[0] ?? null)}
                  />
                </FormField>
              </div>
              {uploadParseErr ? <Alert variant="warning" title={uploadParseErr} /> : null}
              {uploadPreview ? (
                <div className="ies-subblock">
                  <div className="ies-flex ies-flex--wrap" style={{ gap: '8px' }}>
                    <Badge variant="primary" size="sm" label={uploadPreview.id} />
                    <Badge variant="neutral" size="sm" label={`r${uploadPreview.revision}`} />
                    <Badge variant="neutral" size="sm" label={uploadPreview.license} />
                    <span>{`data: ${uploadPreview.dataCount} · assets: ${uploadPreview.mediaCount}`}</span>
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </Card>

        {/* Step 1: 邮箱 OTP */}
        <Card title={pt('ies.eco.submit_step1')}>
          <div className="ies-stack">
            <div className="ies-form-row">
              <Input
                value={submitEmail}
                onChange={(e) => handleSubmitEmailChange(e.target.value)}
                placeholder="author@example.com"
                aria-label={pt('ies.eco.submit_email')}
              />
              <Button
                size="sm"
                variant="secondary"
                loading={subBusy}
                disabled={!submitEmail.trim() || !publicEmailConsent}
                onClick={() => void handleRequestOtp()}
              >
                {pt('ies.eco.send_otp')}
              </Button>
            </div>
            <p className="ies-text-secondary" style={{ margin: 0, fontSize: '0.85rem' }}>
              {pt('ies.eco.submit_email_notice')}
            </p>
            <Checkbox
              id="sub-email-consent"
              checked={publicEmailConsent}
              onChange={(e) => handlePublicEmailConsentChange(e.target.checked)}
              label={pt('ies.eco.submit_email_consent')}
            />
          </div>
        </Card>

        {/* Step 2: 校验 OTP */}
        {challengeToken && publicEmailConsent ? (
          <Card title={pt('ies.eco.submit_step2')}>
            <div className="ies-form-row">
              <Input
                value={otpCode}
                onChange={(e) => setOtpCode(e.target.value)}
                placeholder="6-digit OTP"
                aria-label={pt('ies.eco.otp_code')}
              />
              <Button size="sm" variant="primary" loading={subBusy} onClick={() => void handleVerifyOtp()}>
                {pt('ies.eco.verify_otp')}
              </Button>
            </div>
          </Card>
        ) : null}

        {/* Step 3: 确认提交 PR（不再重复填写元信息） */}
        {isSubmitTokenValidForCurrentEmail ? (
          <Card title={pt('ies.eco.submit_step3')}>
            <div className="ies-flex" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '12px' }}>
              <span className="ies-text-secondary">
                {source === 'workbench'
                  ? (zh
                      ? `即将投稿：${effectiveWorkbenchPack?.packed.filename ?? ''}`
                      : `Ready to submit: ${effectiveWorkbenchPack?.packed.filename ?? ''}`)
                  : (uploadFile
                      ? (zh ? `即将投稿：${uploadFile.name}` : `Ready to submit: ${uploadFile.name}`)
                      : (zh ? '请先选择上方制品压缩包' : 'Select a ZIP archive above first'))}
              </span>
              <Button
                variant="primary"
                size="md"
                loading={subBusy}
                disabled={source === 'workbench' ? (!workbenchReadyToSubmit || !effectiveWorkbenchPack) : !uploadFile}
                onClick={() => void handleSubmitPr()}
              >
                {pt('ies.eco.submit_pr_btn')}
              </Button>
            </div>
          </Card>
        ) : null}
      </div>
    </Dialog>
  )
}
