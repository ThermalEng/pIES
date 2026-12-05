/**
 * ISSUE-05: project PlanningConfig editor (separate from CalculationConfig).
 * The saved revision is project-wide; the effective finance snapshot must exist
 * before the backend accepts the first save.
 */
import { useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'

import { Alert, Button, Card, EmptyState, FormField, Input, Select, Spinner, Textarea } from '../components/ui'
import {
  EMPTY_PLANNING,
  getPlanningConfig,
  planningDraftToYaml,
  planningFromYaml,
  planningToYaml,
  savePlanningConfig,
} from '../features/config'
import type { PlanningConfigBody, PlanningConstraintDto, PlanningVariableDto } from '../features/config'
import { getModel } from '../features/modeling'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import { errorMessage, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import { ApiError } from '../types'
import SystemEquationsEditor from './SystemEquationsEditor'

type Sense = '' | 'minimize' | 'maximize'
type VariableRow = {
  id: number
  name: string
  device_ref: string
  parameter: string
  lower_bound: string
  upper_bound: string
  unit: string
  manual?: boolean
}
type ConstraintRow = {
  id: number
  name: string
  type: string
  expression: string
  enabled: boolean
  references?: PlanningConstraintDto['references']
}

const CONSTRAINT_TYPES = [
  'load_balance',
  'capacity_limit',
  'co2_limit',
  'annual_purchase_cost_limit',
  'ratio',
  'step_relation',
  'amount_relation',
]

export default function PlanningPage() {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const { id } = useParams()
  const projectId = id === undefined ? undefined : Number(id)
  const nextRowId = useRef(0)
  const newId = () => ++nextRowId.current
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [revision, setRevision] = useState<number | null>(null)
  const [sense, setSense] = useState<Sense>('')
  const [expression, setExpression] = useState('')
  const [variables, setVariables] = useState<VariableRow[]>([])
  const [constraints, setConstraints] = useState<ConstraintRow[]>([])
  const [baseConfig, setBaseConfig] = useState<PlanningConfigBody | null>(null)
  const [view, setView] = useState<'form' | 'document'>('form')
  const [documentText, setDocumentText] = useState(planningToYaml(EMPTY_PLANNING))
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [devices, setDevices] = useState<Array<{ ref: string; name: string }>>([])
  const [devicesError, setDevicesError] = useState<string | null>(null)

  function applyConfig(body: PlanningConfigBody | null, rev: number | null) {
    setBaseConfig(body)
    setDocumentText(planningToYaml(body ?? EMPTY_PLANNING))
    populateForm(body)
    setRevision(rev)
    setFormError(null)
    setNotice(null)
  }

  function populateForm(body: PlanningConfigBody | null) {
    const rawSense = body?.objective.sense
    setSense(rawSense === 'minimize' || rawSense === 'maximize' ? rawSense : '')
    setExpression(body?.objective.expression ?? '')
    setVariables(Object.entries(body?.variables ?? {}).map(([name, value]) => ({
      id: newId(),
      name,
      device_ref: value.device_ref,
      parameter: value.parameter,
      lower_bound: value.lower_bound ?? '',
      upper_bound: value.upper_bound ?? '',
      unit: value.unit ?? '',
    })))
    setConstraints(Object.entries(body?.constraints ?? {}).map(([name, value]) => ({
      id: newId(),
      name,
      type: value.type,
      expression: value.expression,
      enabled: value.enabled !== false,
      references: value.references,
    })))
  }

  useEffect(() => {
    if (projectId === undefined) {
      setLoading(false)
      return
    }
    let cancelled = false
    setLoading(true)
    setLoadError(null)
    void getPlanningConfig(projectId).then(
      (saved) => {
        if (!cancelled) applyConfig(saved.planning_config, saved.revision)
      },
      (err: unknown) => {
        if (cancelled) return
        if (err instanceof ApiError && err.status === 404) {
          applyConfig(null, null)
        } else {
          setLoadError(errorMessage(err))
        }
      },
    ).finally(() => { if (!cancelled) setLoading(false) })
    void getModel(projectId).then(
      (res) => {
        if (!cancelled) {
          setDevices(res.model.devices.map((d) => ({
            ref: d.ref,
            name: d.display_name,
          })))
        }
      },
      (err: unknown) => {
        if (!cancelled) setDevicesError(errorMessage(err))
      },
    )
    return () => { cancelled = true }
    // Component instance is re-mounted by project workbench when projectId changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])

  function updateVariable(rowId: number, patch: Partial<VariableRow>) {
    setVariables((current) => current.map((row) => row.id === rowId ? { ...row, ...patch } : row))
  }

  function updateConstraint(rowId: number, patch: Partial<ConstraintRow>) {
    setConstraints((current) => current.map((row) => row.id === rowId ? { ...row, ...patch } : row))
  }

  function buildConfig(): PlanningConfigBody | null {
    if (!sense || !expression.trim() || variables.length === 0) {
      setFormError(pt('ies.planning.required'))
      return null
    }
    const variableMap: Record<string, PlanningVariableDto> = {}
    for (const row of variables) {
      const name = row.name.trim()
      if (!name || !row.device_ref.trim() || !row.parameter.trim() || Object.hasOwn(variableMap, name)) {
        setFormError(pt('ies.planning.variable_invalid'))
        return null
      }
      variableMap[name] = {
        device_ref: row.device_ref.trim(),
        parameter: row.parameter.trim(),
        lower_bound: row.lower_bound.trim() || null,
        upper_bound: row.upper_bound.trim() || null,
        unit: row.unit.trim() || null,
      }
    }
    const constraintMap: Record<string, PlanningConstraintDto> = {}
    for (const row of constraints) {
      const name = row.name.trim()
      if (!name || !row.type || !row.expression.trim() || Object.hasOwn(constraintMap, name)) {
        setFormError(pt('ies.planning.constraint_invalid'))
        return null
      }
      constraintMap[name] = {
        type: row.type,
        expression: row.expression.trim(),
        enabled: row.enabled,
        ...(row.references ? { references: row.references } : {}),
      }
    }
    setFormError(null)
    return {
      ...(baseConfig ?? EMPTY_PLANNING),
      objective: { ...(baseConfig?.objective ?? {}), sense, expression: expression.trim() },
      variables: variableMap,
      constraints: constraintMap,
    }
  }

  function switchView(target: 'form' | 'document') {
    if (target === view || saving) return
    if (target === 'document') {
      setDocumentText(planningDraftToYaml(
        {
          ...(baseConfig ?? EMPTY_PLANNING),
          objective: { ...(baseConfig?.objective ?? {}), sense, expression },
        },
        variables.map((row) => [row.name, {
          device_ref: row.device_ref,
          parameter: row.parameter,
          lower_bound: row.lower_bound || null,
          upper_bound: row.upper_bound || null,
          unit: row.unit || null,
        }]),
        constraints.map((row) => [row.name, {
          type: row.type,
          expression: row.expression,
          enabled: row.enabled,
          ...(row.references ? { references: row.references } : {}),
        }]),
      ))
    } else {
      try {
        const parsed = planningFromYaml(documentText)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) ||
            !parsed.objective || typeof parsed.objective !== 'object' || Array.isArray(parsed.objective) ||
            (parsed.variables !== undefined && (typeof parsed.variables !== 'object' || Array.isArray(parsed.variables))) ||
            (parsed.constraints !== undefined && (typeof parsed.constraints !== 'object' || Array.isArray(parsed.constraints)))) {
          throw new Error('Planning YAML root needs an objective mapping')
        }
        setBaseConfig(parsed)
        populateForm(parsed)
      } catch (err) {
        setFormError(String(err instanceof Error ? err.message : err))
        return
      }
    }
    setFormError(null)
    setView(target)
  }

  async function handleSave() {
    if (projectId === undefined) return
    let body: PlanningConfigBody
    if (view === 'document') {
      try {
        body = planningFromYaml(documentText)
      } catch (err) {
        setFormError(String(err instanceof Error ? err.message : err))
        return
      }
    } else {
      const form = buildConfig()
      if (!form) return
      body = form
    }
    setSaving(true)
    setNotice(null)
    try {
      const saved = await savePlanningConfig(projectId, body)
      applyConfig(saved.planning_config, saved.revision)
      setNotice(pt('ies.planning.saved', { revision: saved.revision }))
    } catch (err) {
      setFormError(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  if (projectId === undefined) return <EmptyState icon="info" title={pt('ies.planning.no_project')} />
  if (loading) return <div className="ies-page-placeholder"><Spinner size="lg" /></div>
  if (loadError) return <div className="ies-page-placeholder"><Alert variant="error">{loadError}</Alert></div>

  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header">
        <div>
          <h2 className="ies-page-title">{pt('ies.planning.title')}</h2>
          <p className="ies-page-subtitle">
            {revision === null ? pt('ies.planning.unsaved') : pt('ies.planning.revision', { revision })}
          </p>
        </div>
        <Button onClick={() => void handleSave()} loading={saving}>
          {pt('ies.planning.save')}
        </Button>
      </div>
      <p className="ies-text-secondary" style={{ margin: 0 }}>{pt('ies.planning.intro')}</p>
      <div className="ies-flex ies-flex--between ies-flex--wrap">
        <div className="ies-segmented" role="group" aria-label={pt('ies.planning.view_label')}>
          <button
            type="button"
            className={`ies-segmented__btn${view === 'form' ? ' is-active' : ''}`}
            aria-pressed={view === 'form'}
            disabled={saving}
            onClick={() => switchView('form')}
          >
            {pt('ies.planning.form_tab')}
          </button>
          <button
            type="button"
            className={`ies-segmented__btn${view === 'document' ? ' is-active' : ''}`}
            aria-pressed={view === 'document'}
            disabled={saving}
            onClick={() => switchView('document')}
          >
            {pt('ies.planning.document_tab')}
          </button>
        </div>
      </div>
      {notice && <Alert variant="success">{notice}</Alert>}
      {formError && <Alert variant="error">{formError}</Alert>}
      <PlatformSemanticsAlert error={semanticsError} />

      {/* A saved/reloaded revision replaces the entire form. Prevent edits in flight. */}
      <fieldset disabled={saving} className="ies-fieldset-reset">
      {view === 'document' ? (
        <Card title={pt('ies.planning.document_tab')}>
          <FormField label={pt('ies.planning.document_label')} htmlFor="planning-yaml"
            hint={pt('ies.planning.document_hint')}>
            <Textarea id="planning-yaml" className="ies-code-textarea" value={documentText} spellCheck={false}
              onChange={(e) => setDocumentText(e.target.value)} rows={18} />
          </FormField>
        </Card>
      ) : (<>
      <Card title={pt('ies.planning.objective')}>
        <div className="ies-form-grid--bounded">
          <FormField
            label={pt('ies.planning.sense')}
            htmlFor="planning-sense"
            required
            semantics={domainSemantics(platformSemantics, 'planning', 'sense')}
            activeOption={sense}
          >
            <Select id="planning-sense" value={sense} onChange={(e) => setSense(e.target.value as Sense)}>
              <option value="">{pt('ies.planning.choose')}</option>
              <option value="minimize">{pt('ies.planning.minimize')}</option>
              <option value="maximize">{pt('ies.planning.maximize')}</option>
            </Select>
          </FormField>
        </div>
        <FormField
          label={pt('ies.planning.expression')}
          htmlFor="planning-expression"
          required
          hint={pt('ies.planning.expression_hint')}
          semantics={domainSemantics(platformSemantics, 'planning', 'objective_expression')}
        >
          <Textarea id="planning-expression" className="ies-code-textarea ies-textarea--compact" value={expression} onChange={(e) => setExpression(e.target.value)}
            rows={2} />
        </FormField>
      </Card>

      <Card title={pt('ies.planning.variables')}>
        <p className="ies-text-secondary ies-mb-2">{pt('ies.planning.variables_help')}</p>
        {variables.map((row, index) => (
          <div key={row.id} className="ies-item-divider">
            <div className="ies-flex ies-flex--between ies-mb-2">
              <strong>{pt('ies.planning.variable_number', { number: index + 1 })}</strong>
              <Button size="sm" variant="danger-outline" onClick={() => setVariables((current) => current.filter((x) => x.id !== row.id))}>
                {pt('ies.planning.remove')}
              </Button>
            </div>
            <div className="ies-form-grid--compact">
              <FormField label={pt('ies.planning.name')} htmlFor={'planning-var-name-' + row.id} required>
                <Input id={'planning-var-name-' + row.id} value={row.name} onChange={(e) => updateVariable(row.id, { name: e.target.value })} />
              </FormField>
              <FormField label={pt('ies.planning.device_ref')} htmlFor={'planning-var-device-' + row.id} required>
                {devicesError ? (
                  <div>
                    <span className="ies-form-message ies-form-message--error" style={{ display: 'block', marginBottom: 'var(--ies-space-1)' }}>
                      {devicesError}
                    </span>
                    <Input
                      id={'planning-var-device-' + row.id}
                      value={row.device_ref}
                      placeholder={zh ? '手动输入实例引用（如 pv_new）' : 'Enter instance ref (e.g. pv_new)'}
                      onChange={(e) => updateVariable(row.id, { device_ref: e.target.value })}
                    />
                  </div>
                ) : devices.length > 0 && !row.manual ? (
                  <div>
                    <Select
                      id={'planning-var-device-' + row.id}
                      value={row.device_ref}
                      onChange={(e) => updateVariable(row.id, { device_ref: e.target.value })}
                    >
                      <option value="">{pt('ies.planning.choose')}</option>
                      {row.device_ref && !devices.some((d) => d.ref === row.device_ref) && (
                        <option value={row.device_ref}>{zh ? `${row.device_ref}（当前引用）` : `${row.device_ref} (current)`}</option>
                      )}
                      {devices.map((d) => (
                        <option key={d.ref} value={d.ref}>
                          {d.name === d.ref ? d.name : `${d.name} (${d.ref})`}
                        </option>
                      ))}
                    </Select>
                    <div className="ies-mt-2">
                      <button
                        type="button"
                        className="ies-link-button"
                        onClick={() => updateVariable(row.id, { manual: true })}
                      >
                        {zh ? '手动输入引用' : 'Enter ref manually'}
                      </button>
                    </div>
                  </div>
                ) : (
                  <div>
                    <Input
                      id={'planning-var-device-' + row.id}
                      value={row.device_ref}
                      placeholder={zh ? '输入实例引用（如 pv_new）' : 'Enter instance ref (e.g. pv_new)'}
                      onChange={(e) => updateVariable(row.id, { device_ref: e.target.value })}
                    />
                    {devices.length > 0 && (
                      <div className="ies-mt-2">
                        <button
                          type="button"
                          className="ies-link-button"
                          onClick={() => updateVariable(row.id, { manual: false })}
                        >
                          {zh ? '从设备列表选择' : 'Pick from device list'}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </FormField>
              <FormField label={pt('ies.planning.parameter')} htmlFor={'planning-var-param-' + row.id} required>
                <Input id={'planning-var-param-' + row.id} value={row.parameter} onChange={(e) => updateVariable(row.id, { parameter: e.target.value })} />
              </FormField>
              <FormField
                label={pt('ies.planning.lower')}
                htmlFor={'planning-var-lower-' + row.id}
                semantics={domainSemantics(platformSemantics, 'planning', 'lower_bound')}
              >
                <Input id={'planning-var-lower-' + row.id} value={row.lower_bound} onChange={(e) => updateVariable(row.id, { lower_bound: e.target.value })} />
              </FormField>
              <FormField
                label={pt('ies.planning.upper')}
                htmlFor={'planning-var-upper-' + row.id}
                semantics={domainSemantics(platformSemantics, 'planning', 'upper_bound')}
              >
                <Input id={'planning-var-upper-' + row.id} value={row.upper_bound} onChange={(e) => updateVariable(row.id, { upper_bound: e.target.value })} />
              </FormField>
              <FormField label={pt('ies.planning.unit')} htmlFor={'planning-var-unit-' + row.id}>
                <Input id={'planning-var-unit-' + row.id} value={row.unit} onChange={(e) => updateVariable(row.id, { unit: e.target.value })} />
              </FormField>
            </div>
          </div>
        ))}
        <div className="ies-mt-3">
          <Button variant="secondary" onClick={() => setVariables((current) => [...current, {
            id: newId(), name: '', device_ref: '', parameter: '', lower_bound: '', upper_bound: '', unit: '',
          }])}>{pt('ies.planning.add_variable')}</Button>
        </div>
      </Card>

      <Card title={pt('ies.planning.constraints')}>
        <p className="ies-text-secondary ies-mb-2">{pt('ies.planning.constraints_help')}</p>
        {constraints.length === 0 ? (
          <p className="ies-text-note" style={{ margin: 0 }}>
            {zh ? '当前尚未添加命名规划约束，可按需点击下方按钮新增。' : 'No named planning constraints yet. Click below to add one if needed.'}
          </p>
        ) : null}
        {constraints.map((row, index) => (
          <div key={row.id} className="ies-item-divider">
            <div className="ies-flex ies-flex--between ies-mb-2">
              <strong>{pt('ies.planning.constraint_number', { number: index + 1 })}</strong>
              <Button size="sm" variant="danger-outline" onClick={() => setConstraints((current) => current.filter((x) => x.id !== row.id))}>
                {pt('ies.planning.remove')}
              </Button>
            </div>
            <div className="ies-form-grid--compact">
              <FormField label={pt('ies.planning.name')} htmlFor={'planning-con-name-' + row.id} required>
                <Input id={'planning-con-name-' + row.id} value={row.name} onChange={(e) => updateConstraint(row.id, { name: e.target.value })} />
              </FormField>
              <FormField
                label={pt('ies.planning.constraint_type')}
                htmlFor={'planning-con-type-' + row.id}
                required
                semantics={domainSemantics(platformSemantics, 'planning', 'constraint_type')}
                activeOption={row.type}
              >
                <Select id={'planning-con-type-' + row.id} value={row.type} onChange={(e) => updateConstraint(row.id, { type: e.target.value })}>
                  <option value="">{pt('ies.planning.choose')}</option>
                  {CONSTRAINT_TYPES.map((type) => <option key={type} value={type}>{type}</option>)}
                </Select>
              </FormField>
              <FormField label={pt('ies.planning.constraint_enabled')} htmlFor={'planning-con-enabled-' + row.id}>
                <Select id={'planning-con-enabled-' + row.id} value={row.enabled ? 'true' : 'false'} onChange={(e) => updateConstraint(row.id, { enabled: e.target.value === 'true' })}>
                  <option value="true">{pt('ies.planning.enabled')}</option>
                  <option value="false">{pt('ies.planning.disabled')}</option>
                </Select>
              </FormField>
            </div>
            <FormField label={pt('ies.planning.expression')} htmlFor={'planning-con-expression-' + row.id} required>
              <Textarea id={'planning-con-expression-' + row.id} className="ies-code-textarea" value={row.expression}
                onChange={(e) => updateConstraint(row.id, { expression: e.target.value })} rows={2} />
            </FormField>
            {row.type === 'step_relation' && (
              <p className="ies-text-note">{pt('ies.planning.step_references_hint')}</p>
            )}
            {row.type === 'amount_relation' && (
              <p className="ies-text-note">{pt('ies.planning.amount_references_hint')}</p>
            )}
          </div>
        ))}
        <div className="ies-mt-3">
          <Button variant="secondary" onClick={() => setConstraints((current) => [...current, {
            id: newId(), name: '', type: '', expression: '', enabled: true,
          }])}>{pt('ies.planning.add_constraint')}</Button>
        </div>
      </Card>
      </>)}
      </fieldset>
      <SystemEquationsEditor key={projectId} projectId={projectId} />
    </div>
  )
}
