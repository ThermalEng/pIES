/**
 * 宿主项目只读历史封存证据与算后评价配置面板（ADR-0026 / Slice 3B.1）。
 *
 * - 当项目包导入干净实例（无本地 Task 记录）时，可直接从此面板打开并查看
 *   全部已封存的单任务与跨项目增量评价报告（只读，不伪造本地 Task）。
 * - 同步支持创建/编辑宿主项目算后评价配置、触发反应式增量重算、切换历史修订，
 *   并通过 EvaluationReportSection 查看值封存算后评价报告。
 */

import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  Badge,
  Button,
  Card,
  FormField,
  Input,
  Select,
  Table,
  TBody,
  TD,
  Textarea,
  TH,
  THead,
  TR,
} from '../../components/ui'
import { useI18n } from '../../i18n'
import type { EvaluationReportBlock } from '../../types'
import {
  getImportedEvidence,
  getPostSolveEvidence,
  listImportedEvidence,
  listPostSolveEvaluations,
  listPostSolveRevisions,
  savePostSolveEvaluation,
} from './api'
import type {
  ImportedEvidenceDetail,
  ImportedEvidenceSummary,
  PostSolveConfigListItem,
  PostSolveEvidenceDetail,
  PostSolveRevisionItem,
} from './api'
import { EvaluationReportSection } from './EvaluationReportView'

export interface HostEvidencePanelTaskOption {
  id: number
  label: string
}

export interface HostEvidencePanelEvaluatorOption {
  ref: string
  label: string
}

interface ConfigFormState {
  configId: number | null
  name: string
  evaluatorRef: string
  candidateTaskId: string
  baselineTaskId: string
  candidateOriginalTaskId: string | null
  candidateEvidencePackageId: number | null
  baselineOriginalTaskId: string | null
  baselineEvidencePackageId: number | null
  parametersText: string
}

function emptyFormState(defaultTaskId?: number, tasks: HostEvidencePanelTaskOption[] = []): ConfigFormState {
  const candidate = defaultTaskId ?? tasks[0]?.id
  return {
    configId: null,
    name: '',
    evaluatorRef: '',
    candidateTaskId: candidate !== undefined ? String(candidate) : '',
    baselineTaskId: '',
    candidateOriginalTaskId: null,
    candidateEvidencePackageId: null,
    baselineOriginalTaskId: null,
    baselineEvidencePackageId: null,
    parametersText: '{}',
  }
}

export function HostEvidenceAndPostSolvePanel({
  projectId,
  taskId,
  tasks = [],
  evaluators = [],
  evaluatorsError = null,
}: {
  projectId: number
  taskId?: number
  tasks?: HostEvidencePanelTaskOption[]
  evaluators?: HostEvidencePanelEvaluatorOption[]
  evaluatorsError?: string | null
}) {
  const { locale } = useI18n()
  const zh = locale === 'zh'

  const [imported, setImported] = useState<ImportedEvidenceSummary[]>([])
  const [postSolve, setPostSolve] = useState<PostSolveConfigListItem[]>([])
  const [importedError, setImportedError] = useState<string | null>(null)
  const [postSolveError, setPostSolveError] = useState<string | null>(null)

  // 只读导入历史证据查看状态
  const [selectedPkgId, setSelectedPkgId] = useState<number | null>(null)
  const [detail, setDetail] = useState<ImportedEvidenceDetail | null>(null)
  const [importedDetailError, setImportedDetailError] = useState<string | null>(null)

  // 算后评价修订与值封存报告查看状态
  const [selectedConfigId, setSelectedConfigId] = useState<number | null>(null)
  const [revisions, setRevisions] = useState<PostSolveRevisionItem[]>([])
  const [revisionsError, setRevisionsError] = useState<string | null>(null)
  const [selectedPostSolvePkgId, setSelectedPostSolvePkgId] = useState<number | null>(null)
  const [postSolveDetail, setPostSolveDetail] = useState<PostSolveEvidenceDetail | null>(null)
  const [postSolveDetailError, setPostSolveDetailError] = useState<string | null>(null)

  // 算后评价新建/编辑表单状态
  const [formOpen, setFormOpen] = useState(false)
  const [form, setForm] = useState<ConfigFormState>(() => emptyFormState(taskId, tasks))
  const [saveBusy, setSaveBusy] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null)

  const refreshPostSolveList = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const items = await listPostSolveEvaluations(projectId, taskId, signal)
        if (!signal?.aborted) {
          setPostSolve(items)
          setPostSolveError(null)
        }
      } catch (err) {
        if (!signal?.aborted) setPostSolveError(String(err))
      }
    },
    [projectId, taskId],
  )

  useEffect(() => {
    const ctrl = new AbortController()
    setImportedError(null)
    setPostSolveError(null)
    Promise.allSettled([
      listImportedEvidence(projectId, ctrl.signal),
      listPostSolveEvaluations(projectId, taskId, ctrl.signal),
    ]).then(([impResult, psResult]) => {
      if (ctrl.signal.aborted) return
      if (impResult.status === 'fulfilled') {
        const impItems = impResult.value
        setImported(impItems)
        setImportedError(null)
        if (taskId === undefined && impItems.length > 0 && impItems[0].package_id !== null) {
          setSelectedPkgId(impItems[0].package_id)
        }
      } else {
        setImported([])
        setImportedError(String(impResult.reason))
      }
      if (psResult.status === 'fulfilled') {
        setPostSolve(psResult.value)
        setPostSolveError(null)
      } else {
        setPostSolve([])
        setPostSolveError(String(psResult.reason))
      }
    })
    return () => ctrl.abort()
  }, [projectId, taskId])

  useEffect(() => {
    if (selectedPkgId === null) {
      setDetail(null)
      setImportedDetailError(null)
      return
    }
    const ctrl = new AbortController()
    setImportedDetailError(null)
    getImportedEvidence(projectId, selectedPkgId, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setDetail(res)
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          setDetail(null)
          setImportedDetailError(String(err))
        }
      })
    return () => ctrl.abort()
  }, [projectId, selectedPkgId])

  useEffect(() => {
    if (selectedConfigId === null) {
      setRevisions([])
      setRevisionsError(null)
      setSelectedPostSolvePkgId(null)
      return
    }
    const ctrl = new AbortController()
    setRevisionsError(null)
    listPostSolveRevisions(projectId, selectedConfigId, ctrl.signal)
      .then((items) => {
        if (ctrl.signal.aborted) return
        setRevisions(items)
        if (items.length > 0) {
          setSelectedPostSolvePkgId((prev) =>
            prev !== null && items.some((r) => r.evidence_package_id === prev)
              ? prev
              : items[items.length - 1].evidence_package_id,
          )
        } else {
          setSelectedPostSolvePkgId(null)
        }
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          setRevisions([])
          setSelectedPostSolvePkgId(null)
          setRevisionsError(String(err))
        }
      })
    return () => ctrl.abort()
  }, [projectId, selectedConfigId])

  useEffect(() => {
    if (selectedPostSolvePkgId === null) {
      setPostSolveDetail(null)
      setPostSolveDetailError(null)
      return
    }
    const ctrl = new AbortController()
    setPostSolveDetailError(null)
    getPostSolveEvidence(projectId, selectedPostSolvePkgId, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setPostSolveDetail(res)
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          setPostSolveDetail(null)
          setPostSolveDetailError(String(err))
        }
      })
    return () => ctrl.abort()
  }, [projectId, selectedPostSolvePkgId])

  const openCreateForm = () => {
    setSaveError(null)
    setSaveSuccess(null)
    setForm(emptyFormState(taskId, tasks))
    setFormOpen(true)
  }

  const openEditForm = (item: PostSolveConfigListItem) => {
    setSaveError(null)
    setSaveSuccess(null)
    const bindings = item.config.slot_bindings ?? []
    const candidate = bindings.find((b) => b.role === 'candidate') ?? bindings[0]
    const baseline = bindings.find((b) => b.role === 'baseline') ?? (bindings.length > 1 ? bindings[1] : undefined)
    setForm({
      configId: item.config.id,
      name: item.config.name,
      evaluatorRef: item.config.evaluator_ref,
      candidateTaskId: candidate ? String(candidate.task_id) : '',
      baselineTaskId: baseline ? String(baseline.task_id) : '',
      candidateOriginalTaskId: candidate ? String(candidate.task_id) : null,
      candidateEvidencePackageId: candidate?.evidence_package_id ?? null,
      baselineOriginalTaskId: baseline ? String(baseline.task_id) : null,
      baselineEvidencePackageId: baseline?.evidence_package_id ?? null,
      parametersText: JSON.stringify(item.config.parameters ?? {}, null, 2),
    })
    setFormOpen(true)
  }

  const handleSave = async () => {
    setSaveError(null)
    setSaveSuccess(null)

    const trimmedName = form.name.trim()
    const trimmedRef = form.evaluatorRef.trim()
    const candidateId = Number(form.candidateTaskId)
    const baselineId = form.baselineTaskId ? Number(form.baselineTaskId) : null

    if (!trimmedName) {
      setSaveError(zh ? '请填写配置名称。' : 'Please enter a configuration name.')
      return
    }
    if (!trimmedRef) {
      setSaveError(zh ? '请选择或输入评价器引用（evaluator_ref）。' : 'Please select or enter an evaluator_ref.')
      return
    }
    if (!Number.isInteger(candidateId) || candidateId <= 0) {
      setSaveError(zh ? '请选择候选任务。' : 'Please select a candidate task.')
      return
    }
    if (baselineId !== null && (!Number.isInteger(baselineId) || baselineId <= 0)) {
      setSaveError(zh ? '基准任务无效。' : 'Invalid baseline task.')
      return
    }

    let parsedParams: Record<string, unknown>
    try {
      const raw: unknown = JSON.parse(form.parametersText.trim() || '{}')
      if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
        setSaveError(zh ? '参数必须为 JSON 对象。' : 'Parameters must be a JSON object.')
        return
      }
      parsedParams = raw as Record<string, unknown>
    } catch (err) {
      setSaveError(zh ? `参数 JSON 格式错误：${String(err)}` : `Invalid parameters JSON: ${String(err)}`)
      return
    }

    const candidateEvPkgId =
      form.configId !== null &&
      form.candidateOriginalTaskId === form.candidateTaskId &&
      form.candidateEvidencePackageId !== null
        ? form.candidateEvidencePackageId
        : undefined
    const baselineEvPkgId =
      form.configId !== null &&
      form.baselineOriginalTaskId === form.baselineTaskId &&
      form.baselineEvidencePackageId !== null
        ? form.baselineEvidencePackageId
        : undefined

    const slotBindings: Array<{ task_id: number; role?: string | null; evidence_package_id?: number | null }> = [
      {
        task_id: candidateId,
        role: 'candidate',
        ...(candidateEvPkgId !== undefined ? { evidence_package_id: candidateEvPkgId } : {}),
      },
    ]
    if (baselineId !== null) {
      slotBindings.push({
        task_id: baselineId,
        role: 'baseline',
        ...(baselineEvPkgId !== undefined ? { evidence_package_id: baselineEvPkgId } : {}),
      })
    }

    setSaveBusy(true)
    try {
      const res = await savePostSolveEvaluation(projectId, {
        ...(form.configId !== null ? { config_id: form.configId } : {}),
        name: trimmedName,
        evaluator_ref: trimmedRef,
        parameters: parsedParams,
        slot_bindings: slotBindings,
      })
      setSaveSuccess(
        res.reused
          ? (zh ? '配置已保存（未变更，复用既有运行结果）。' : 'Configuration saved (unchanged, reused existing run).')
          : (zh ? '配置已保存并已触发反应式增量评价。' : 'Configuration saved and incremental evaluation triggered.'),
      )
      setFormOpen(false)
      await refreshPostSolveList()
      if (selectedConfigId === res.config.id) {
        const revItems = await listPostSolveRevisions(projectId, res.config.id)
        setRevisions(revItems)
        if (revItems.length > 0) {
          setSelectedPostSolvePkgId(revItems[revItems.length - 1].evidence_package_id)
        }
      }
    } catch (err) {
      setSaveError(String(err))
    } finally {
      setSaveBusy(false)
    }
  }

  const hasAnyError = Boolean(
    importedError || postSolveError || importedDetailError || revisionsError || postSolveDetailError || evaluatorsError,
  )
  const shouldShowPostSolveSection = postSolve.length > 0 || tasks.length > 0 || Boolean(postSolveError) || Boolean(evaluatorsError)

  if (imported.length === 0 && !shouldShowPostSolveSection && !hasAnyError) return null

  const postSolveReports = (postSolveDetail?.content?.compute_result?.outputs?.evaluation_reports ?? []) as unknown as EvaluationReportBlock[]
  const selectedConfigItem = postSolve.find((p) => p.config.id === selectedConfigId) ?? null

  return (
    <div className="ies-stack" data-host-evidence-panel={projectId}>
      {shouldShowPostSolveSection ? (
        <div className="ies-section" data-post-solve-section="true">
          <div className="ies-form-row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
            <h3 className="ies-section-subtitle">
              {zh ? '算后评价配置与状态' : 'Post-Solve Evaluations'}
            </h3>
            {tasks.length > 0 ? (
              <Button size="sm" variant="primary" onClick={openCreateForm} data-testid="post-solve-new-btn">
                {zh ? '新建算后评价' : 'New Post-Solve Evaluation'}
              </Button>
            ) : null}
          </div>

          {postSolveError ? (
            <Alert
              variant="error"
              title={zh ? '算后评价配置加载失败' : 'Failed to load post-solve evaluations'}
            >
              {postSolveError}
            </Alert>
          ) : null}
          {evaluatorsError ? (
            <Alert
              variant="warning"
              title={zh ? '评价器目录加载失败（仍可手动输入 evaluator_ref）' : 'Failed to load evaluator catalog (you can still enter evaluator_ref manually)'}
            >
              {evaluatorsError}
            </Alert>
          ) : null}
          {saveSuccess ? (
            <Alert variant="success" closable onClose={() => setSaveSuccess(null)}>
              {saveSuccess}
            </Alert>
          ) : null}
          {saveError ? (
            <Alert variant="error" closable onClose={() => setSaveError(null)}>
              {saveError}
            </Alert>
          ) : null}

          {formOpen ? (
            <Card
              title={
                form.configId !== null
                  ? (zh ? `编辑算后评价配置 #${form.configId}` : `Edit Post-Solve Evaluation #${form.configId}`)
                  : (zh ? '新建算后评价配置' : 'New Post-Solve Evaluation')
              }
              className="ies-section"
            >
              <div className="ies-stack" data-post-solve-form="true">
                <FormField label={zh ? '配置名称' : 'Configuration Name'} required htmlFor="ps-name">
                  <Input
                    id="ps-name"
                    value={form.name}
                    onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                    placeholder={zh ? '例如：技改有无对比' : 'e.g. Incremental Finance Comparison'}
                  />
                </FormField>

                {evaluators.length > 0 ? (
                  <FormField label={zh ? '选择评价器插件' : 'Select Evaluator Plugin'} htmlFor="ps-eval-select">
                    <Select
                      id="ps-eval-select"
                      value={evaluators.some((ev) => ev.ref === form.evaluatorRef) ? form.evaluatorRef : ''}
                      onChange={(e) => {
                        if (e.target.value) setForm((f) => ({ ...f, evaluatorRef: e.target.value }))
                      }}
                    >
                      <option value="">{zh ? '— 从目录选择或下方手动输入 —' : '— Select from catalog or enter below —'}</option>
                      {evaluators.map((ev) => (
                        <option key={ev.ref} value={ev.ref}>
                          {ev.label}
                        </option>
                      ))}
                    </Select>
                  </FormField>
                ) : null}

                <FormField label={zh ? '评价器引用 (evaluator_ref)' : 'Evaluator Reference (evaluator_ref)'} required htmlFor="ps-eval-ref">
                  <Input
                    id="ps-eval-ref"
                    value={form.evaluatorRef}
                    onChange={(e) => setForm((f) => ({ ...f, evaluatorRef: e.target.value }))}
                    placeholder="ies.evaluator.incremental_finance@1.0.0"
                  />
                </FormField>

                <FormField label={zh ? '候选任务（槽位 candidate）' : 'Candidate Task (slot: candidate)'} required htmlFor="ps-candidate-task">
                  <Select
                    id="ps-candidate-task"
                    value={form.candidateTaskId}
                    onChange={(e) => setForm((f) => ({ ...f, candidateTaskId: e.target.value }))}
                  >
                    <option value="">{zh ? '— 请选择任务 —' : '— Select task —'}</option>
                    {tasks.map((tk) => (
                      <option key={tk.id} value={tk.id}>
                        {tk.label}
                      </option>
                    ))}
                  </Select>
                </FormField>

                <FormField label={zh ? '基准任务（槽位 baseline，可选）' : 'Baseline Task (slot: baseline, optional)'} htmlFor="ps-baseline-task">
                  <Select
                    id="ps-baseline-task"
                    value={form.baselineTaskId}
                    onChange={(e) => setForm((f) => ({ ...f, baselineTaskId: e.target.value }))}
                  >
                    <option value="">{zh ? '无（单任务评价）' : 'None (single-task evaluation)'}</option>
                    {tasks.map((tk) => (
                      <option key={tk.id} value={tk.id}>
                        {tk.label}
                      </option>
                    ))}
                  </Select>
                </FormField>

                <FormField label={zh ? '参数 (JSON 对象)' : 'Parameters (JSON object)'} htmlFor="ps-params">
                  <Textarea
                    id="ps-params"
                    rows={5}
                    value={form.parametersText}
                    onChange={(e) => setForm((f) => ({ ...f, parametersText: e.target.value }))}
                    className="ies-mono"
                  />
                </FormField>

                <div className="ies-form-row">
                  <Button variant="primary" size="sm" loading={saveBusy} onClick={() => void handleSave()} data-testid="post-solve-save-btn">
                    {zh ? '保存并运行' : 'Save & Run'}
                  </Button>
                  <Button variant="secondary" size="sm" disabled={saveBusy} onClick={() => setFormOpen(false)}>
                    {zh ? '取消' : 'Cancel'}
                  </Button>
                </div>
              </div>
            </Card>
          ) : null}

          {postSolve.length > 0 ? (
            <Table aria-label={zh ? '算后评价配置' : 'Post-Solve Evaluations'}>
              <THead>
                <TR>
                  <TH>{zh ? '配置名称' : 'Name'}</TH>
                  <TH>{zh ? '评价器' : 'Evaluator'}</TH>
                  <TH>{zh ? '状态' : 'Status'}</TH>
                  <TH>{zh ? '证据 ID' : 'Evidence ID'}</TH>
                  <TH>{zh ? '说明' : 'Notes'}</TH>
                  <TH>{zh ? '操作' : 'Actions'}</TH>
                </TR>
              </THead>
              <TBody>
                {postSolve.map((item) => {
                  const status = item.latest_run?.status ?? '—'
                  const termMsg = item.latest_run?.termination_reason?.message
                  const hasEvidence = item.latest_evidence_package_id !== null
                  return (
                    <TR key={item.config.id}>
                      <TD>{item.config.name}</TD>
                      <TD className="ies-mono">{item.config.evaluator_ref}</TD>
                      <TD>
                        <Badge label={status} />
                      </TD>
                      <TD className="ies-mono">{item.latest_evidence_package_id ?? '—'}</TD>
                      <TD>
                        {typeof termMsg === 'string' ? termMsg : null}
                        {item.external_update_available ? (
                          <span className="ies-text-note">
                            {zh
                              ? ' 外部绑定任务存在新修订（只读提示，未自动重算）'
                              : ' Newer revision available on external task (read-only notice)'}
                          </span>
                        ) : null}
                      </TD>
                      <TD>
                        <div className="ies-form-row">
                          {tasks.length > 0 ? (
                            <Button size="sm" variant="secondary" onClick={() => openEditForm(item)}>
                              {zh ? '编辑' : 'Edit'}
                            </Button>
                          ) : null}
                          <Button
                            size="sm"
                            variant={selectedConfigId === item.config.id ? 'primary' : 'secondary'}
                            disabled={!hasEvidence}
                            onClick={() => setSelectedConfigId(item.config.id)}
                          >
                            {zh ? '查看报告' : 'View Report'}
                          </Button>
                        </div>
                      </TD>
                    </TR>
                  )
                })}
              </TBody>
            </Table>
          ) : null}

          {selectedConfigId !== null ? (
            <Card
              title={
                selectedConfigItem
                  ? (zh ? `算后评价报告：${selectedConfigItem.config.name}` : `Post-Solve Report: ${selectedConfigItem.config.name}`)
                  : (zh ? `算后评价报告 #${selectedConfigId}` : `Post-Solve Report #${selectedConfigId}`)
              }
              actions={
                <Button size="sm" variant="secondary" onClick={() => setSelectedConfigId(null)}>
                  {zh ? '关闭' : 'Close'}
                </Button>
              }
              className="ies-section"
            >
              <div className="ies-stack" data-post-solve-report-viewer={selectedConfigId}>
                {revisionsError ? (
                  <Alert variant="error" title={zh ? '历史修订加载失败' : 'Failed to load revisions'}>
                    {revisionsError}
                  </Alert>
                ) : null}

                {revisions.length > 0 ? (
                  <FormField label={zh ? '选择历史修订' : 'Select Revision'} htmlFor="ps-revision-select">
                    <Select
                      id="ps-revision-select"
                      value={selectedPostSolvePkgId ?? ''}
                      onChange={(e) => {
                        const v = Number(e.target.value)
                        setSelectedPostSolvePkgId(Number.isFinite(v) && v > 0 ? v : null)
                      }}
                    >
                      {revisions.map((rev) => (
                        <option key={rev.evidence_package_id} value={rev.evidence_package_id}>
                          #{rev.evidence_package_id} · rev {rev.config_revision} · {rev.status}
                          {rev.created_at ? ` · ${rev.created_at}` : ''}
                        </option>
                      ))}
                    </Select>
                  </FormField>
                ) : !revisionsError ? (
                  <Alert variant="info" title={zh ? '暂无已封存的评价修订。' : 'No sealed revisions yet.'} />
                ) : null}

                {postSolveDetailError ? (
                  <Alert variant="error" title={zh ? '算后评价证据加载失败' : 'Failed to load post-solve evidence'}>
                    {postSolveDetailError}
                  </Alert>
                ) : null}

                {postSolveDetail ? (
                  postSolveReports.length > 0 ? (
                    <EvaluationReportSection reports={postSolveReports} />
                  ) : (
                    <Alert
                      variant="info"
                      title={
                        zh
                          ? `证据包 #${postSolveDetail.evidence_package_id} 已封存（${postSolveDetail.status}），不包含 evaluation_reports 报告块。`
                          : `Evidence package #${postSolveDetail.evidence_package_id} is sealed (${postSolveDetail.status}) without evaluation_reports blocks.`
                      }
                    />
                  )
                ) : null}
              </div>
            </Card>
          ) : null}
        </div>
      ) : null}

      {importedError ? (
        <div className="ies-section">
          <Alert
            variant="error"
            title={zh ? '已导入的历史封存证据加载失败' : 'Failed to load imported historical evidence'}
          >
            {importedError}
          </Alert>
        </div>
      ) : null}

      {imported.length > 0 ? (
        <div className="ies-section" data-imported-evidence-list="true">
          <h3 className="ies-section-subtitle">
            {zh ? '已导入的历史封存证据（只读）' : 'Imported Sealed Historical Evidence (Read-Only)'}
          </h3>
          <Alert
            variant="info"
            title={
              zh
                ? '此列表来自导入的项目包历史封存证据，不伪造本地任务；仅供只读查看。'
                : 'Loaded from imported project package sealed evidence without fabricating local tasks (read-only).'
            }
          />
          <Table aria-label={zh ? '已导入的历史封存证据' : 'Imported Sealed Evidence'}>
            <THead>
              <TR>
                <TH>{zh ? '证据 ID' : 'Package ID'}</TH>
                <TH>{zh ? '类型' : 'Kind'}</TH>
                <TH>{zh ? '评价器' : 'Evaluators'}</TH>
                <TH>{zh ? '操作' : 'Action'}</TH>
              </TR>
            </THead>
            <TBody>
              {imported.map((item, idx) => (
                <TR key={`${item.package_id ?? idx}`}>
                  <TD>{item.package_id ?? '—'}</TD>
                  <TD>{item.evidence_kind}</TD>
                  <TD>{item.evaluator_refs.join(', ') || '—'}</TD>
                  <TD>
                    {item.package_id !== null ? (
                      <Button
                        size="sm"
                        variant={selectedPkgId === item.package_id ? 'primary' : 'secondary'}
                        onClick={() => setSelectedPkgId(item.package_id)}
                      >
                        {zh ? '查看报告' : 'Open Report'}
                      </Button>
                    ) : (
                      '—'
                    )}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>

          {importedDetailError ? (
            <Alert variant="error" title={zh ? '历史证据报告加载失败' : 'Failed to load historical evidence report'}>
              {importedDetailError}
            </Alert>
          ) : null}

          {detail ? (
            <div className="ies-section" data-imported-evidence-detail={detail.package_id}>
              <EvaluationReportSection
                reports={(detail.evaluation_reports ?? []) as unknown as EvaluationReportBlock[]}
              />
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
