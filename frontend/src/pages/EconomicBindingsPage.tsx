/**
 * Explicit instance cost, metered energy and natural-month demand bindings.
 * No financial assumptions or device-to-finance inference. Both complete
 * sections are saved together through the existing optimistic draft commands.
 */
import { useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Link } from 'react-router-dom'

import { Alert, Badge, Button, Card, FormField, Input, Select, Spinner } from '../components/ui'
import { getBindingDraft, saveBindings } from '../features/assembly-bindings'
import type { BindingDraft, CostBindingDto, CostOccurrenceDto, DriverTargetDto, TariffBindingDto, DemandBindingDto } from '../features/assembly-bindings'
import { getPlanningConfig } from '../features/config'
import { getEffectiveFinance } from '../features/finance'
import { listDeviceTypes } from '../features/modeling'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import { ApiError } from '../types'
import type { DeviceTypeSpec } from '../types'
import { errorMessage, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'

type Aggregation = '' | 'integrate_positive' | 'sum_positive'
type DriverRow = {
  id: number
  name: string
  source: '' | 'property' | 'interface'
  target: string
  aggregation: Aggregation
}
type OccurrenceKind = '' | 'always' | 'construction_unit'
type OccurrenceRow = {
  id: number
  path: string
  kind: OccurrenceKind
  unitRef: string
}
type CostRow = {
  instance: string
  mode: '' | 'none' | 'costed'
  financeType: string
  drivers: DriverRow[]
  occurrences: OccurrenceRow[]
}
type TariffRow = {
  id: number
  bindingId: string
  price: string
  instance: string
  interfaceId: string
  aggregation: Aggregation
}
type DemandRow = {
  id: number
  billingId: string
  charge: string
  instance: string
  interfaceId: string
}
type EffectiveCatalog = {
  financeTypes: Record<string, Record<string, unknown>>
  prices: Record<string, { carrier: string; direction: string }>
  demandCharges: Record<string, { rate: { value: string; unit: string } }>
}

const AGGREGATIONS: Exclude<Aggregation, ''>[] = ['integrate_positive', 'sum_positive']

function errorDetails(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null
  const parts = [err.code, err.location ? JSON.stringify(err.location) : '', Object.keys(err.params).length ? JSON.stringify(err.params) : '']
  return parts.filter(Boolean).join(' · ')
}

/** Only for suggestions: read declared finance drivers, never choose a driver binding. */
function declaredDrivers(catalog: EffectiveCatalog | null, financeType: string): string[] {
  const entry = catalog?.financeTypes[financeType]
  if (!entry) return []
  const names = new Set<string>()
  for (const key of ['upfront_capex', 'annual_fixed_om', 'period_variable_om']) {
    const component = entry[key] as {
      linear?: Record<string, unknown>
      items?: Record<string, { linear?: Record<string, unknown> }>
    } | undefined
    for (const name of Object.keys(component?.linear ?? {})) names.add(name)
    for (const item of Object.values(component?.items ?? {})) {
      for (const name of Object.keys(item?.linear ?? {})) names.add(name)
    }
  }
  return [...names].sort()
}

/** Suggest declared cost component / leaf paths from the effective finance catalog. */
function declaredCostPaths(catalog: EffectiveCatalog | null, financeType: string, assetOrigin?: string): string[] {
  const entry = catalog?.financeTypes[financeType]
  if (!entry) return []
  const components = assetOrigin === 'existing'
    ? ['annual_fixed_om', 'period_variable_om']
    : ['upfront_capex', 'annual_fixed_om', 'period_variable_om']
  const paths = new Set<string>()
  for (const key of components) {
    const comp = entry[key] as {
      fixed?: unknown
      linear?: Record<string, unknown>
      items?: Record<string, { fixed?: unknown; linear?: Record<string, unknown> }>
    } | undefined
    if (!comp) continue
    let hasLeaf = false
    if (comp.fixed !== undefined && comp.fixed !== null) {
      paths.add(`${key}.fixed`)
      hasLeaf = true
    }
    for (const d of Object.keys(comp.linear ?? {})) {
      paths.add(`${key}.linear.${d}`)
      hasLeaf = true
    }
    for (const [itemId, item] of Object.entries(comp.items ?? {})) {
      const prefix = `${key}.items.${itemId}`
      let itemHasLeaf = false
      if (item?.fixed !== undefined && item?.fixed !== null) {
        paths.add(`${prefix}.fixed`)
        itemHasLeaf = true
      }
      for (const d of Object.keys(item?.linear ?? {})) {
        paths.add(`${prefix}.linear.${d}`)
        itemHasLeaf = true
      }
      if (itemHasLeaf) {
        paths.add(prefix)
        hasLeaf = true
      }
    }
    if (hasLeaf) paths.add(key)
  }
  return [...paths].sort()
}

export default function EconomicBindingsPage() {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const kindLabel = (kind?: string) => {
    if (kind === 'existing') return zh ? '存量' : 'Existing'
    if (kind === 'new') return zh ? '新建' : 'New'
    return kind ?? ''
  }
  const aggLabel = (agg: Exclude<Aggregation, ''>) => {
    if (agg === 'integrate_positive') return zh ? '正向积分（integrate_positive）' : 'Integrate positive'
    if (agg === 'sum_positive') return zh ? '正向求和（sum_positive）' : 'Sum positive'
    return agg
  }
  const carrierLabel = (carrier: string) => {
    const map: Record<string, [string, string]> = {
      electricity: ['电', 'Electricity'],
      heat: ['热', 'Heat'],
      gas: ['燃气', 'Gas'],
      cool: ['冷', 'Cooling'],
    }
    return map[carrier]?.[zh ? 0 : 1] ?? carrier
  }
  const dirLabel = (dir: string) => {
    if (dir === 'purchase') return zh ? '购入' : 'Purchase'
    if (dir === 'sale') return zh ? '售出' : 'Sale'
    return dir
  }
  const { id } = useParams()
  const projectId = id === undefined ? undefined : Number(id)
  const counter = useRef(0)
  const newId = () => ++counter.current
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [revision, setRevision] = useState<number | null>(null)
  const [devices, setDevices] = useState<BindingDraft['devices']>([])
  const [descriptors, setDescriptors] = useState<DeviceTypeSpec[]>([])
  const [catalog, setCatalog] = useState<EffectiveCatalog | null>(null)
  const [constructionUnits, setConstructionUnits] = useState<Record<string, { device_ref: string }>>({})
  const [costs, setCosts] = useState<CostRow[]>([])
  const [orphans, setOrphans] = useState<string[]>([])
  const [tariffs, setTariffs] = useState<TariffRow[]>([])
  const [demands, setDemands] = useState<DemandRow[]>([])
  const [busy, setBusy] = useState<'save' | 'reload' | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [formError, setFormError] = useState<string | null>(null)
  const [formDetail, setFormDetail] = useState<string | null>(null)

  function deviceSpec(instance: string): DeviceTypeSpec | undefined {
    const type = devices.find((d) => d.name === instance)?.device_type
    return descriptors.find((d) => d.type_id === type)
  }

  function applyDraft(draft: BindingDraft) {
    const names = new Set(draft.devices.map((d) => d.name))
    setDevices(draft.devices)
    setCosts(draft.devices.map((device) => {
      const binding = draft.instances[device.name]
      return {
        instance: device.name,
        mode: binding?.type ?? '',
        financeType: binding?.type === 'costed' ? binding.finance_type : '',
        drivers: binding?.type === 'costed' ? Object.entries(binding.drivers).map(([name, target]) => ({
          id: newId(),
          name,
          source: 'property' in target ? 'property' as const : 'interface' as const,
          target: 'property' in target ? target.property : target.interface,
          aggregation: 'aggregation' in target ? target.aggregation : '' as const,
        })) : [],
        occurrences: binding?.type === 'costed' && binding.cost_occurrence
          ? Object.entries(binding.cost_occurrence).map(([path, cond]) => ({
              id: newId(),
              path,
              kind: cond.kind,
              unitRef: cond.kind === 'construction_unit' ? cond.unit_ref : '',
            }))
          : [],
      }
    }))
    setOrphans(Object.keys(draft.instances).filter((name) => !names.has(name)))
    setTariffs(Object.entries(draft.tariffs).map(([bindingId, binding]) => ({
      id: newId(),
      bindingId,
      price: binding.price,
      instance: binding.instance,
      interfaceId: binding.interface,
      aggregation: binding.aggregation,
    })))
    setDemands(Object.entries(draft.demands).map(([billingId, binding]) => ({
      id: newId(),
      billingId,
      charge: binding.charge,
      instance: binding.instance,
      interfaceId: binding.interface,
    })))
    setRevision(draft.revision)
    setNotice(null)
    setFormError(null)
    setFormDetail(null)
  }

  async function reload(project: number, cancelled: () => boolean) {
    const [draft, specs, effective, planning] = await Promise.all([
      getBindingDraft(project),
      listDeviceTypes(project),
      getEffectiveFinance(project).catch((err: unknown) => {
        if (err instanceof ApiError && err.status === 404) return null
        throw err
      }),
      getPlanningConfig(project).catch((err: unknown) => {
        if (err instanceof ApiError && err.status === 404) return null
        throw err
      }),
    ])
    if (cancelled()) return
    setDescriptors(specs)
    setConstructionUnits(planning?.planning_config?.construction_units ?? {})
    setCatalog(effective ? {
      financeTypes: effective.effective_finance_config.finance_types as EffectiveCatalog['financeTypes'],
      prices: effective.effective_finance_config.energy_prices as EffectiveCatalog['prices'],
      demandCharges: effective.effective_finance_config.demand_charges as EffectiveCatalog['demandCharges'],
    } : null)
    applyDraft(draft)
  }

  useEffect(() => {
    if (projectId === undefined) { setLoading(false); return }
    let cancelled = false
    setLoading(true)
    setLoadError(null)
    void reload(projectId, () => cancelled).catch((err: unknown) => {
      if (!cancelled) setLoadError(errorMessage(err))
    }).finally(() => {
      if (!cancelled) setLoading(false)
    })
    return () => { cancelled = true }
    // Project workbench remounts on projectId change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])

  function updateCost(instance: string, change: Partial<CostRow>) {
    setCosts((all) => all.map((c) => c.instance === instance ? { ...c, ...change } : c))
  }
  function updateDriver(instance: string, id: number, change: Partial<DriverRow>) {
    setCosts((all) => all.map((c) => c.instance === instance
      ? { ...c, drivers: c.drivers.map((d) => d.id === id ? { ...d, ...change } : d) }
      : c))
  }
  function updateOccurrence(instance: string, id: number, change: Partial<OccurrenceRow>) {
    setCosts((all) => all.map((c) => c.instance === instance
      ? { ...c, occurrences: c.occurrences.map((o) => o.id === id ? { ...o, ...change } : o) }
      : c))
  }
  function updateTariff(id: number, change: Partial<TariffRow>) {
    setTariffs((all) => all.map((r) => r.id === id ? { ...r, ...change } : r))
  }

  function updateDemand(id: number, change: Partial<DemandRow>) {
    setDemands((all) => all.map((r) => r.id === id ? { ...r, ...change } : r))
  }

  function buildPayload(): { instances: Record<string, CostBindingDto>; tariffs: Record<string, TariffBindingDto>; demands: Record<string, DemandBindingDto> } | null {
    if (orphans.length > 0) {
      setFormError(pt('ies.bindings.orphans_error'))
      return null
    }
    const instances: Record<string, CostBindingDto> = {}
    for (const cost of costs) {
      if (!cost.mode) {
        setFormError(pt('ies.bindings.unassigned', { instance: cost.instance }))
        return null
      }
      if (cost.mode === 'none') { instances[cost.instance] = { type: 'none' }; continue }
      if (!cost.financeType) {
        setFormError(pt('ies.bindings.finance_required', { instance: cost.instance }))
        return null
      }
      const drivers: Record<string, DriverTargetDto> = {}
      for (const row of cost.drivers) {
        const name = row.name.trim(), target = row.target.trim()
        if (!name || !target || !row.source || (row.source === 'interface' && !row.aggregation) || Object.hasOwn(drivers, name)) {
          setFormError(pt('ies.bindings.driver_invalid', { instance: cost.instance }))
          return null
        }
        drivers[name] = row.source === 'property'
          ? { property: target }
          : { interface: target, aggregation: row.aggregation as Exclude<Aggregation, ''> }
      }
      const costOccurrence: Record<string, CostOccurrenceDto> = {}
      for (const occ of cost.occurrences) {
        const path = occ.path.trim()
        const unitRef = occ.unitRef.trim()
        if (!path || !occ.kind || (occ.kind === 'construction_unit' && !unitRef) || Object.hasOwn(costOccurrence, path)) {
          setFormError(
            zh
              ? `设备 ${cost.instance} 的成本发生条件配置不完整或存在重复路径`
              : `Incomplete or duplicate cost_occurrence entry for device ${cost.instance}`,
          )
          return null
        }
        costOccurrence[path] = occ.kind === 'construction_unit'
          ? { kind: 'construction_unit', unit_ref: unitRef }
          : { kind: 'always' }
      }
      instances[cost.instance] = Object.keys(costOccurrence).length > 0
        ? { type: 'costed', finance_type: cost.financeType, drivers, cost_occurrence: costOccurrence }
        : { type: 'costed', finance_type: cost.financeType, drivers }
    }

    const bindings: Record<string, TariffBindingDto> = {}
    for (const row of tariffs) {
      const name = row.bindingId.trim()
      if (!name || !row.price || !row.instance || !row.interfaceId.trim() || !row.aggregation || Object.hasOwn(bindings, name)) {
        setFormError(pt('ies.bindings.tariff_invalid'))
        return null
      }
      bindings[name] = {
        price: row.price,
        instance: row.instance,
        interface: row.interfaceId.trim(),
        aggregation: row.aggregation,
      }
    }
    const demandBindings: Record<string, DemandBindingDto> = {}
    for (const row of demands) {
      const name = row.billingId.trim()
      if (!name || !row.charge || !row.instance || !row.interfaceId || Object.hasOwn(demandBindings, name)
        || Object.hasOwn(instances, name) || Object.hasOwn(bindings, name)) {
        setFormError(pt('ies.bindings.demand_invalid'))
        return null
      }
      demandBindings[name] = { charge: row.charge, instance: row.instance, interface: row.interfaceId }
    }
    setFormError(null)
    setFormDetail(null)
    return { instances, tariffs: bindings, demands: demandBindings }
  }

  async function save() {
    if (projectId === undefined || revision === null || !catalog || busy) return
    const payload = buildPayload()
    if (!payload) return
    setBusy('save')
    setNotice(null)
    try {
      await saveBindings(projectId, payload.instances, payload.tariffs, payload.demands)
      // Read back the actual saved draft, not a locally fabricated saved state.
      const draft = await getBindingDraft(projectId)
      applyDraft(draft)
      setNotice(pt('ies.bindings.saved', { revision: draft.revision }))
    } catch (err) {
      setFormError(errorMessage(err))
      setFormDetail(errorDetails(err))
    } finally {
      setBusy(null)
    }
  }

  async function reloadLatest() {
    if (projectId === undefined || busy) return
    setBusy('reload')
    try {
      await reload(projectId, () => false)
    } catch (err) {
      setFormError(errorMessage(err))
      setFormDetail(errorDetails(err))
    } finally {
      setBusy(null)
    }
  }

  if (projectId === undefined) return <Alert variant="error">{pt('ies.bindings.no_project')}</Alert>
  if (loading) return <div className="ies-page-placeholder"><Spinner size="lg" /></div>
  if (loadError) return <Alert variant="error">{loadError}</Alert>

  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header">
        <div>
          <h2 className="ies-page-title">{pt('ies.bindings.title')}</h2>
          <p className="ies-page-subtitle">{pt('ies.bindings.revision', { revision: revision ?? '—' })}</p>
        </div>
        <div className="ies-flex">
          <Button variant="secondary" onClick={() => void reloadLatest()} loading={busy === 'reload'} disabled={busy !== null}>{pt('ies.bindings.reload')}</Button>
          <Button onClick={() => void save()} loading={busy === 'save'} disabled={busy !== null || !catalog}>{pt('ies.bindings.save')}</Button>
        </div>
      </div>
      <p className="ies-text-secondary" style={{ margin: 0 }}>{pt('ies.bindings.intro')}</p>
      {catalog === null && (
        <Alert variant="warning">
          {pt('ies.bindings.no_effective')} <Link to={'/projects/' + projectId + '/finance'} className="ies-inline-link">{pt('ies.bindings.finance_link')}</Link>
        </Alert>
      )}
      {notice && <Alert variant="success">{notice}</Alert>}
      {formError && <Alert variant="error" title={formError}>{formDetail}</Alert>}
      <PlatformSemanticsAlert error={semanticsError} />
      {devices.length === 0 && <Alert variant="info">{pt('ies.bindings.no_devices')}</Alert>}
      {orphans.length > 0 && (
        <Card title={pt('ies.bindings.orphans')}>
          <p className="ies-text-secondary ies-mb-2">{pt('ies.bindings.orphans_hint')}</p>
          {orphans.map((name) => (
            <div key={name} className="ies-flex ies-flex--between ies-item-divider">
              <strong className="ies-mono">{name}</strong>
              <Button size="sm" variant="danger-outline" disabled={busy !== null}
                onClick={() => setOrphans((current) => current.filter((v) => v !== name))}>
                {pt('ies.bindings.remove')}
              </Button>
            </div>
          ))}
        </Card>
      )}

      <fieldset disabled={busy !== null} className="ies-fieldset-reset">
        <Card title={pt('ies.bindings.cost_title')}>
          <p className="ies-text-secondary ies-mb-2">{pt('ies.bindings.cost_help')}</p>
          {costs.map((cost) => {
            const device = devices.find((d) => d.name === cost.instance)
            const spec = deviceSpec(cost.instance)
            const driverNames = declaredDrivers(catalog, cost.financeType)
            const costPathSuggestions = declaredCostPaths(catalog, cost.financeType, device?.kind)
            const unitSuggestions = Object.entries(constructionUnits)
              .filter(([, unit]) => unit?.device_ref === cost.instance)
              .map(([unitId]) => unitId)
              .sort()
            return (
              <div key={cost.instance} className="ies-item-divider">
                <div className="ies-binding-device__row">
                  <div className="ies-binding-device__id">
                    <strong className="ies-mono">{cost.instance}</strong>
                    {device?.device_type ? <Badge size="sm" variant="neutral" label={device.device_type} /> : null}
                    {device?.kind ? <Badge size="sm" variant="neutral" label={kindLabel(device.kind)} /> : null}
                  </div>
                  <div className="ies-binding-device__controls">
                    <FormField
                      label={pt('ies.bindings.cost_mode')}
                      htmlFor={'binding-mode-' + cost.instance}
                      required
                      semantics={domainSemantics(platformSemantics, 'economic_bindings', 'cost_mode')}
                      activeOption={cost.mode}
                    >
                      <Select id={'binding-mode-' + cost.instance} value={cost.mode}
                        onChange={(e) => updateCost(cost.instance, { mode: e.target.value as CostRow['mode'] })}>
                        <option value="">{pt('ies.bindings.choose')}</option>
                        <option value="none">{pt('ies.bindings.none')}</option>
                        <option value="costed">{pt('ies.bindings.costed')}</option>
                      </Select>
                    </FormField>
                    {cost.mode === 'costed' && (
                      <FormField
                        label={pt('ies.bindings.finance_type')}
                        htmlFor={'binding-finance-' + cost.instance}
                        required
                        semantics={domainSemantics(platformSemantics, 'economic_bindings', 'finance_type')}
                      >
                        <Select id={'binding-finance-' + cost.instance} value={cost.financeType}
                          onChange={(e) => updateCost(cost.instance, { financeType: e.target.value })}>
                          <option value="">{pt('ies.bindings.choose')}</option>
                          {cost.financeType && !Object.hasOwn(catalog?.financeTypes ?? {}, cost.financeType) &&
                            <option value={cost.financeType}>{cost.financeType}</option>}
                          {Object.keys(catalog?.financeTypes ?? {}).sort().map((name) => <option key={name} value={name}>{name}</option>)}
                        </Select>
                      </FormField>
                    )}
                  </div>
                </div>
                {cost.mode === 'costed' && <div className="ies-binding-driver-list">
                  <p className="ies-text-note ies-mb-2">
                    {pt('ies.bindings.available_drivers', { names: driverNames.join(', ') || '—' })}
                  </p>
                  {cost.drivers.map((row, idx) => (
                    <div key={row.id} className="ies-item-divider--dashed">
                      <div className="ies-flex ies-flex--between ies-mb-2">
                        <span className="ies-text-note">{zh ? `驱动因子 #${idx + 1}` : `Driver #${idx + 1}`}</span>
                        <Button size="sm" variant="danger-outline" onClick={() => updateCost(cost.instance, { drivers: cost.drivers.filter((d) => d.id !== row.id) })}>{pt('ies.bindings.remove_driver')}</Button>
                      </div>
                      <div className="ies-form-grid--compact">
                        <FormField label={pt('ies.bindings.driver_name')} htmlFor={'binding-driver-' + row.id} required>
                          <Input id={'binding-driver-' + row.id} list={'binding-driver-choices-' + cost.instance} value={row.name}
                            onChange={(e) => updateDriver(cost.instance, row.id, { name: e.target.value })} />
                        </FormField>
                        <FormField
                          label={pt('ies.bindings.driver_source')}
                          htmlFor={'binding-source-' + row.id}
                          required
                          semantics={domainSemantics(platformSemantics, 'economic_bindings', 'driver_source')}
                          activeOption={row.source}
                        >
                          <Select id={'binding-source-' + row.id} value={row.source}
                            onChange={(e) => updateDriver(cost.instance, row.id, { source: e.target.value as DriverRow['source'], target: '', aggregation: '' })}>
                            <option value="">{pt('ies.bindings.choose')}</option>
                            <option value="property">{zh ? '设备属性（property）' : 'Property'}</option>
                            <option value="interface">{zh ? '设备接口（interface）' : 'Interface'}</option>
                          </Select>
                        </FormField>
                        <FormField label={pt('ies.bindings.driver_target')} htmlFor={'binding-target-' + row.id} required>
                          <Input id={'binding-target-' + row.id} value={row.target}
                            list={row.source === 'property' ? 'binding-props-' + cost.instance : 'binding-ports-' + cost.instance}
                            onChange={(e) => updateDriver(cost.instance, row.id, { target: e.target.value })} />
                        </FormField>
                        {row.source === 'interface' && <FormField
                          label={pt('ies.bindings.aggregation')}
                          htmlFor={'binding-agg-' + row.id}
                          required
                          semantics={domainSemantics(platformSemantics, 'economic_bindings', 'aggregation')}
                          activeOption={row.aggregation}
                        >
                          <Select id={'binding-agg-' + row.id} value={row.aggregation}
                            onChange={(e) => updateDriver(cost.instance, row.id, { aggregation: e.target.value as Aggregation })}>
                            <option value="">{pt('ies.bindings.choose')}</option>
                            {AGGREGATIONS.map((a) => <option key={a} value={a}>{aggLabel(a)}</option>)}
                          </Select>
                        </FormField>}
                      </div>
                    </div>
                  ))}
                  <datalist id={'binding-driver-choices-' + cost.instance}>{driverNames.map((n) => <option key={n} value={n} />)}</datalist>
                  <datalist id={'binding-props-' + cost.instance}>{Object.keys(spec?.parameters ?? {}).map((n) => <option key={n} value={n} />)}</datalist>
                  <datalist id={'binding-ports-' + cost.instance}>{(spec?.ports ?? []).map((p) => <option key={p.name} value={p.name} />)}</datalist>
                  <div className="ies-mt-2">
                    <Button variant="secondary" size="sm" onClick={() => updateCost(cost.instance, { drivers: [...cost.drivers, { id: newId(), name: '', source: '', target: '', aggregation: '' }] })}>{pt('ies.bindings.add_driver')}</Button>
                  </div>
                  <div className="ies-mt-3" style={{ borderTop: '1px dashed var(--ies-border-subtle)', paddingTop: 'var(--ies-space-3)' }}>
                    <p className="ies-text-note ies-mb-2">
                      {zh
                        ? `成本发生条件（cost_occurrence）：可选绑定建设单元（当前设备可用单元：${unitSuggestions.join(', ') || '—'}）`
                        : `Cost occurrence (cost_occurrence): optional construction unit binding (units for device: ${unitSuggestions.join(', ') || '—'})`}
                    </p>
                    {cost.occurrences.map((occ, idx) => (
                      <div key={occ.id} className="ies-item-divider--dashed">
                        <div className="ies-flex ies-flex--between ies-mb-2">
                          <span className="ies-text-note">{zh ? `发生条件 #${idx + 1}` : `Occurrence #${idx + 1}`}</span>
                          <Button
                            size="sm"
                            variant="danger-outline"
                            onClick={() => updateCost(cost.instance, { occurrences: cost.occurrences.filter((o) => o.id !== occ.id) })}
                          >
                            {pt('ies.bindings.remove')}
                          </Button>
                        </div>
                        <div className="ies-form-grid--compact">
                          <FormField label={zh ? '成本路径（path）' : 'Cost path'} htmlFor={'binding-occ-path-' + occ.id} required>
                            <Input
                              id={'binding-occ-path-' + occ.id}
                              list={'binding-cost-paths-' + cost.instance}
                              placeholder="upfront_capex.fixed"
                              value={occ.path}
                              onChange={(e) => updateOccurrence(cost.instance, occ.id, { path: e.target.value })}
                            />
                          </FormField>
                          <FormField label={zh ? '触发方式（kind）' : 'Occurrence kind'} htmlFor={'binding-occ-kind-' + occ.id} required>
                            <Select
                              id={'binding-occ-kind-' + occ.id}
                              value={occ.kind}
                              onChange={(e) => updateOccurrence(cost.instance, occ.id, {
                                kind: e.target.value as OccurrenceKind,
                                unitRef: e.target.value === 'construction_unit' ? occ.unitRef : '',
                              })}
                            >
                              <option value="">{pt('ies.bindings.choose')}</option>
                              <option value="always">{zh ? '始终发生（always）' : 'Always (always)'}</option>
                              <option value="construction_unit">{zh ? '关联建设单元（construction_unit）' : 'Construction unit (construction_unit)'}</option>
                            </Select>
                          </FormField>
                          {occ.kind === 'construction_unit' && (
                            <FormField label={zh ? '建设单元（unit_ref）' : 'Construction unit (unit_ref)'} htmlFor={'binding-occ-unit-' + occ.id} required>
                              <Input
                                id={'binding-occ-unit-' + occ.id}
                                list={'binding-unit-refs-' + cost.instance}
                                placeholder={unitSuggestions[0] ?? 'pv_build'}
                                value={occ.unitRef}
                                onChange={(e) => updateOccurrence(cost.instance, occ.id, { unitRef: e.target.value })}
                              />
                            </FormField>
                          )}
                        </div>
                      </div>
                    ))}
                    <datalist id={'binding-cost-paths-' + cost.instance}>
                      {costPathSuggestions.map((p) => <option key={p} value={p} />)}
                    </datalist>
                    <datalist id={'binding-unit-refs-' + cost.instance}>
                      {unitSuggestions.map((u) => <option key={u} value={u} />)}
                    </datalist>
                    <div className="ies-mt-2">
                      <Button
                        variant="secondary"
                        size="sm"
                        data-testid={'add-cost-occurrence-' + cost.instance}
                        onClick={() => updateCost(cost.instance, {
                          occurrences: [
                            ...cost.occurrences,
                            {
                              id: newId(),
                              path: '',
                              kind: unitSuggestions.length > 0 ? 'construction_unit' : 'always',
                              unitRef: unitSuggestions[0] ?? '',
                            },
                          ],
                        })}
                      >
                        {zh ? '添加成本发生条件' : 'Add cost occurrence'}
                      </Button>
                    </div>
                  </div>
                </div>}
              </div>
            )
          })}
        </Card>

        <Card title={pt('ies.bindings.tariff_title')}>
          <p className="ies-text-secondary ies-mb-2">{pt('ies.bindings.tariff_help')}</p>
          {tariffs.map((row, idx) => {
            const spec = deviceSpec(row.instance)
            return (
              <div key={row.id} className="ies-item-divider">
                <div className="ies-flex ies-flex--between ies-mb-2">
                  <strong className="ies-mono">{row.bindingId || `#${idx + 1}`}</strong>
                  <Button size="sm" variant="danger-outline" onClick={() => setTariffs((all) => all.filter((v) => v.id !== row.id))}>{pt('ies.bindings.remove')}</Button>
                </div>
                <div className="ies-form-grid--compact">
                  <FormField label={pt('ies.bindings.binding_id')} htmlFor={'tariff-id-' + row.id} required>
                    <Input id={'tariff-id-' + row.id} value={row.bindingId} onChange={(e) => updateTariff(row.id, { bindingId: e.target.value })} />
                  </FormField>
                  <FormField
                    label={pt('ies.bindings.price')}
                    htmlFor={'tariff-price-' + row.id}
                    required
                    semantics={domainSemantics(platformSemantics, 'economic_bindings', 'tariff_price')}
                  >
                    <Select id={'tariff-price-' + row.id} value={row.price} onChange={(e) => updateTariff(row.id, { price: e.target.value })}>
                      <option value="">{pt('ies.bindings.choose')}</option>
                      {row.price && !Object.hasOwn(catalog?.prices ?? {}, row.price) && <option value={row.price}>{row.price}</option>}
                      {Object.entries(catalog?.prices ?? {}).sort(([a], [b]) => a.localeCompare(b)).map(([id, p]) =>
                        <option key={id} value={id}>{id}（{carrierLabel(p.carrier)} · {dirLabel(p.direction)}）</option>)}
                    </Select>
                  </FormField>
                  <FormField label={pt('ies.bindings.instance')} htmlFor={'tariff-instance-' + row.id} required>
                    <Select id={'tariff-instance-' + row.id} value={row.instance} onChange={(e) => updateTariff(row.id, { instance: e.target.value, interfaceId: '' })}>
                      <option value="">{pt('ies.bindings.choose')}</option>
                      {row.instance && !devices.some((d) => d.name === row.instance) && <option value={row.instance}>{row.instance}</option>}
                      {devices.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
                    </Select>
                  </FormField>
                  <FormField label={pt('ies.bindings.interface')} htmlFor={'tariff-interface-' + row.id} required
                    hint={(() => {
                      const portsText = (spec?.ports ?? []).filter((p) => p.direction === 'in' || p.direction === 'out').map((p) => p.name).join(', ')
                      return portsText ? `${zh ? '可选接口：' : 'Available ports: '}${portsText}` : undefined
                    })()}>
                    <Input id={'tariff-interface-' + row.id} list={'tariff-ports-' + row.id} value={row.interfaceId}
                      onChange={(e) => updateTariff(row.id, { interfaceId: e.target.value })} />
                  </FormField>
                  <FormField
                    label={pt('ies.bindings.aggregation')}
                    htmlFor={'tariff-agg-' + row.id}
                    required
                    semantics={domainSemantics(platformSemantics, 'economic_bindings', 'aggregation')}
                    activeOption={row.aggregation}
                  >
                    <Select id={'tariff-agg-' + row.id} value={row.aggregation} onChange={(e) => updateTariff(row.id, { aggregation: e.target.value as Aggregation })}>
                      <option value="">{pt('ies.bindings.choose')}</option>
                      {AGGREGATIONS.map((a) => <option key={a} value={a}>{aggLabel(a)}</option>)}
                    </Select>
                  </FormField>
                </div>
                <datalist id={'tariff-ports-' + row.id}>{(spec?.ports ?? []).filter((p) => p.direction === 'in' || p.direction === 'out').map((p) => <option key={p.name} value={p.name} />)}</datalist>
              </div>
            )
          })}
          <div className="ies-mt-3">
            <Button variant="secondary" onClick={() => setTariffs((all) => [...all, { id: newId(), bindingId: '', price: '', instance: '', interfaceId: '', aggregation: '' }])}>{pt('ies.bindings.add_tariff')}</Button>
          </div>
        </Card>

        <Card title={pt('ies.bindings.demand_title')}>
          <p className="ies-text-secondary ies-mb-2">{pt('ies.bindings.demand_help')}</p>
          {demands.length === 0 && <p className="ies-text-note">{pt('ies.bindings.demand_empty')}</p>}
          {demands.map((row, idx) => {
            const spec = deviceSpec(row.instance)
            // Public descriptor supplies identity, carrier, direction and unit;
            // assembly remains authoritative for power dimension and nonnegativity.
            const ports = (spec?.ports ?? []).filter((p) => p.direction === 'out' && p.energy_carrier === 'electricity')
            return (
              <div key={row.id} className="ies-item-divider">
                <div className="ies-flex ies-flex--between ies-mb-2">
                  <strong className="ies-mono">{row.billingId || `#${idx + 1}`}</strong>
                  <Button size="sm" variant="danger-outline" onClick={() => setDemands((all) => all.filter((v) => v.id !== row.id))}>{pt('ies.bindings.remove')}</Button>
                </div>
                <div className="ies-form-grid--compact">
                  <FormField
                    label={pt('ies.bindings.demand_id')}
                    htmlFor={'demand-id-' + row.id}
                    required
                    semantics={domainSemantics(platformSemantics, 'economic_bindings', 'demand_billing')}
                  >
                    <Input id={'demand-id-' + row.id} value={row.billingId} onChange={(e) => updateDemand(row.id, { billingId: e.target.value })} />
                  </FormField>
                  <FormField label={pt('ies.bindings.demand_charge')} htmlFor={'demand-charge-' + row.id} required>
                    <Select id={'demand-charge-' + row.id} value={row.charge} onChange={(e) => updateDemand(row.id, { charge: e.target.value })}>
                      <option value="">{pt('ies.bindings.choose')}</option>
                      {row.charge && !Object.hasOwn(catalog?.demandCharges ?? {}, row.charge) && <option value={row.charge}>{row.charge}</option>}
                      {Object.entries(catalog?.demandCharges ?? {}).sort(([a], [b]) => a.localeCompare(b)).map(([charge, item]) =>
                        <option key={charge} value={charge}>{charge} ({item.rate.value} {item.rate.unit})</option>)}
                    </Select>
                  </FormField>
                  <FormField label={pt('ies.bindings.instance')} htmlFor={'demand-instance-' + row.id} required>
                    <Select id={'demand-instance-' + row.id} value={row.instance} onChange={(e) => updateDemand(row.id, { instance: e.target.value, interfaceId: '' })}>
                      <option value="">{pt('ies.bindings.choose')}</option>
                      {row.instance && !devices.some((d) => d.name === row.instance) && <option value={row.instance}>{row.instance}</option>}
                      {devices.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
                    </Select>
                  </FormField>
                  <FormField label={pt('ies.bindings.demand_interface')} htmlFor={'demand-interface-' + row.id} required>
                    <Select id={'demand-interface-' + row.id} value={row.interfaceId} onChange={(e) => updateDemand(row.id, { interfaceId: e.target.value })}>
                      <option value="">{pt('ies.bindings.choose')}</option>
                      {row.interfaceId && !ports.some((p) => p.name === row.interfaceId) && <option value={row.interfaceId}>{row.interfaceId}</option>}
                      {ports.map((p) => <option key={p.name} value={p.name}>{p.name} ({p.unit ?? '—'})</option>)}
                    </Select>
                  </FormField>
                </div>
                {row.instance && ports.length === 0 && <p className="ies-text-note">{pt('ies.bindings.demand_no_ports')}</p>}
              </div>
            )
          })}
          <div className="ies-mt-3">
            <Button variant="secondary" onClick={() => setDemands((all) => [...all, { id: newId(), billingId: '', charge: '', instance: '', interfaceId: '' }])}>{pt('ies.bindings.add_demand')}</Button>
          </div>
        </Card>
      </fieldset>
    </div>
  )
}
