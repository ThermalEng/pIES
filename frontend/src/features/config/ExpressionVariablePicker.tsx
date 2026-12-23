/**
 * 切片 1 (§3.4)：作用域过滤的级联变量光标插入器。
 *
 * - 严格按表达式作用域过滤可选变量类别，防止在 step_relation 中误插全期财务分量；
 * - 记录输入框光标 [selectionStart, selectionEnd]，防粘连自动补单空格；
 * - 插入端口实时流量 [t] 时自动生成唯一合规局部别名并回调注册 references。
 */

import { useState } from 'react'

import { Button, Input, Select } from '../../components/ui'
import type { Device } from '../../types'
import {
  allocateUniqueKey,
  collectCanvasCostComponents,
  connectableFlowPorts,
} from './planningUx'

export type ExpressionScope = 'objective' | 'scalar_constraint' | 'step_relation' | 'amount_relation'

export interface PlanningVariableItem {
  name: string
  device_ref: string
  parameter: string
  unit: string
}

export interface ExpressionVariablePickerProps {
  scope: ExpressionScope
  devices: Device[]
  variables: PlanningVariableItem[]
  currency: string
  zh: boolean
  /** amount_relation 或 step_relation 当前已绑定的 references 映射 */
  existingReferences?: Record<string, unknown>
  /** 额外需要避开的保留名称（如已有规划变量名） */
  reservedNames?: Iterable<string>
  /** 向当前聚焦表达式光标处插入文本，并可选附带新增的 step_relation reference */
  onInsert: (token: string, addedRef?: { alias: string; instance: string; iface: string }) => void
}

type CategoryKey = 'capex_om' | 'energy_tariff' | 'opt_scale' | 'port_flow' | 'step_duration' | 'bound_ref'

export function ExpressionVariablePicker({
  scope,
  devices,
  variables,
  currency,
  zh,
  existingReferences,
  reservedNames,
  onInsert,
}: ExpressionVariablePickerProps) {
  const allowedCategories: Array<{ key: CategoryKey; label: string }> = (() => {
    if (scope === 'step_relation') {
      return [
        { key: 'port_flow', label: zh ? '端口实时流量 [t]' : 'Port Real-time Flow [t]' },
        { key: 'opt_scale', label: zh ? '待优化装机规模' : 'Optimization Scale' },
        { key: 'step_duration', label: zh ? '步长时间 (step_duration)' : 'Step Duration (step_duration)' },
      ]
    }
    if (scope === 'amount_relation') {
      return [
        { key: 'bound_ref', label: zh ? '已绑定金额引用别名' : 'Bound Amount Reference Alias' },
      ]
    }
    return [
      { key: 'capex_om', label: zh ? '设备投资与运维' : 'Device CAPEX & O&M' },
      { key: 'energy_tariff', label: zh ? '能源购售与需量费' : 'Energy Tariffs & Demand' },
      { key: 'opt_scale', label: zh ? '待优化装机规模' : 'Optimization Scale' },
    ]
  })()

  const [category, setCategory] = useState<CategoryKey>(allowedCategories[0].key)
  const effectiveCategory = allowedCategories.some((c) => c.key === category)
    ? category
    : allowedCategories[0].key
  const [level2, setLevel2] = useState('')
  const [level3, setLevel3] = useState('')
  const [constVal, setConstVal] = useState('')
  const [saleHint, setSaleHint] = useState(false)

  const allCostTerms = collectCanvasCostComponents(devices)
  const capexOmTerms = allCostTerms.filter((t) => t.category === 'construction' || t.category === 'maintenance')
  const energyTerms = allCostTerms.filter(
    (t) => t.category === 'energy_purchase' || t.category === 'energy_sale' || t.category === 'max_capacity_charge',
  )

  const capexDevices = Array.from(new Map(capexOmTerms.map((t) => [t.deviceRef, t.deviceName])).entries())
  const energyCarriers = Array.from(new Set(energyTerms.map((t) => t.carrier || 'other')))
  const flowDevices = devices.filter((d) => connectableFlowPorts(d).length > 0)
  const boundRefAliases = Object.keys(existingReferences ?? {})

  const handleInsertSelected = () => {
    setSaleHint(false)
    if (effectiveCategory === 'step_duration') {
      onInsert('step_duration')
      return
    }
    if (effectiveCategory === 'opt_scale') {
      if (!level2) return
      onInsert(level2)
      return
    }
    if (effectiveCategory === 'bound_ref') {
      if (!level2) return
      onInsert(level2)
      return
    }
    if (effectiveCategory === 'capex_om') {
      if (!level3) return
      onInsert(level3)
      return
    }
    if (effectiveCategory === 'energy_tariff') {
      if (!level3) return
      const hit = energyTerms.find((t) => t.term === level3)
      if (hit?.category === 'energy_sale') setSaleHint(true)
      onInsert(level3)
      return
    }
    if (effectiveCategory === 'port_flow') {
      if (!level2 || !level3) return
      // 若已有指向同一 (instance, interface) 的别名则复用，否则分配新唯一别名
      const existingEntries = Object.entries(existingReferences ?? {})
      const reused = existingEntries.find(([, val]) => {
        if (!val || typeof val !== 'object') return false
        const r = val as Record<string, unknown>
        return r.instance === level2 && r.interface === level3
      })
      if (reused) {
        onInsert(`${reused[0]}[t]`)
        return
      }
      const alias = allocateUniqueKey('p', [
        ...existingEntries.map(([k]) => k),
        ...variables.map((v) => v.name),
        ...(reservedNames ?? []),
      ])
      onInsert(`${alias}[t]`, { alias, instance: level2, iface: level3 })
    }
  }

  return (
    <div
      className="ies-subblock"
      style={{ marginTop: 'var(--ies-space-2)', padding: 'var(--ies-space-2)' }}
    >
      <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
        <span className="ies-text-note" style={{ fontWeight: 500 }}>
          {zh ? '光标处插入变量：' : 'Insert at cursor:'}
        </span>
        <Select
          aria-label={zh ? '变量类别' : 'Variable category'}
          value={effectiveCategory}
          onChange={(e) => {
            setCategory(e.target.value as CategoryKey)
            setLevel2('')
            setLevel3('')
            setSaleHint(false)
          }}
        >
          {allowedCategories.map((c) => (
            <option key={c.key} value={c.key}>{c.label}</option>
          ))}
        </Select>

        {effectiveCategory === 'capex_om' ? (
          <>
            <Select
              aria-label={zh ? '选择设备' : 'Select device'}
              value={level2}
              onChange={(e) => { setLevel2(e.target.value); setLevel3('') }}
            >
              <option value="">{zh ? '选择设备' : 'Select device'}</option>
              {capexDevices.map(([ref, name]) => (
                <option key={ref} value={ref}>{name === ref ? name : `${name} (${ref})`}</option>
              ))}
            </Select>
            <Select
              aria-label={zh ? '选择费用分量' : 'Select cost component'}
              value={level3}
              onChange={(e) => setLevel3(e.target.value)}
              disabled={!level2}
            >
              <option value="">{zh ? '选择分量' : 'Select component'}</option>
              {capexOmTerms.filter((t) => t.deviceRef === level2).map((t) => (
                <option key={t.term} value={t.term}>
                  {t.category === 'construction'
                    ? (zh ? '建设投资 (__construction)' : 'CAPEX (__construction)')
                    : (zh ? '维护费用 (__maintenance)' : 'O&M (__maintenance)')}
                </option>
              ))}
            </Select>
          </>
        ) : null}

        {effectiveCategory === 'energy_tariff' ? (
          <>
            <Select
              aria-label={zh ? '选择能源介质' : 'Select carrier'}
              value={level2}
              onChange={(e) => { setLevel2(e.target.value); setLevel3('') }}
            >
              <option value="">{zh ? '选择能源种类' : 'Select carrier'}</option>
              {energyCarriers.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </Select>
            <Select
              aria-label={zh ? '选择购售或需量项' : 'Select tariff term'}
              value={level3}
              onChange={(e) => setLevel3(e.target.value)}
              disabled={!level2}
            >
              <option value="">{zh ? '选择端口分量' : 'Select tariff item'}</option>
              {energyTerms.filter((t) => (t.carrier || 'other') === level2).map((t) => (
                <option key={t.term} value={t.term}>
                  {`${t.deviceName}.${t.portName} · ${
                    t.category === 'energy_purchase'
                      ? (zh ? '购入费用' : 'Purchase')
                      : t.category === 'energy_sale'
                        ? (zh ? '卖出收入' : 'Sale Revenue')
                        : (zh ? '最大需量费' : 'Demand Charge')
                  }`}
                </option>
              ))}
            </Select>
          </>
        ) : null}

        {effectiveCategory === 'opt_scale' ? (
          <Select
            aria-label={zh ? '选择待优化规模' : 'Select optimization scale'}
            value={level2}
            onChange={(e) => setLevel2(e.target.value)}
          >
            <option value="">{zh ? '选择待优化规模' : 'Select scale variable'}</option>
            {variables.map((v, idx) => (
              <option key={v.name} value={v.name}>
                {`${v.parameter || v.name}${v.unit ? ` (${v.unit})` : ''} [${zh ? `待优化规模 #${idx + 1}` : `Scale #${idx + 1}`}]`}
              </option>
            ))}
          </Select>
        ) : null}

        {effectiveCategory === 'port_flow' ? (
          <>
            <Select
              aria-label={zh ? '选择设备' : 'Select device'}
              value={level2}
              onChange={(e) => { setLevel2(e.target.value); setLevel3('') }}
            >
              <option value="">{zh ? '选择设备' : 'Select device'}</option>
              {flowDevices.map((d) => (
                <option key={d.ref} value={d.ref}>
                  {d.display_name === d.ref ? d.display_name : `${d.display_name} (${d.ref})`}
                </option>
              ))}
            </Select>
            <Select
              aria-label={zh ? '选择端口' : 'Select port'}
              value={level3}
              onChange={(e) => setLevel3(e.target.value)}
              disabled={!level2}
            >
              <option value="">{zh ? '选择实时端口' : 'Select port'}</option>
              {(flowDevices.find((d) => d.ref === level2)
                ? connectableFlowPorts(flowDevices.find((d) => d.ref === level2)!)
                : []
              ).map(([pName, spec]) => (
                <option key={pName} value={pName}>
                  {`${pName}${spec.unit ? ` (${spec.unit})` : ''}`}
                </option>
              ))}
            </Select>
          </>
        ) : null}

        {effectiveCategory === 'bound_ref' ? (
          <Select
            aria-label={zh ? '选择已绑定别名' : 'Select bound alias'}
            value={level2}
            onChange={(e) => setLevel2(e.target.value)}
          >
            <option value="">{zh ? '选择已绑定引用' : 'Select reference alias'}</option>
            {boundRefAliases.map((alias) => (
              <option key={alias} value={alias}>{alias}</option>
            ))}
          </Select>
        ) : null}

        <Button
          type="button"
          size="sm"
          variant="secondary"
          onClick={handleInsertSelected}
        >
          {zh ? '插入' : 'Insert'}
        </Button>
      </div>

      <div
        className="ies-flex ies-flex--wrap"
        style={{ gap: 'var(--ies-space-1)', alignItems: 'center', marginTop: 'var(--ies-space-2)' }}
      >
        {['+', '-', '*', '<=', '>=', '==', '(', ')'].map((op) => (
          <Button key={op} type="button" size="sm" variant="secondary" onClick={() => onInsert(op)}>
            {op}
          </Button>
        ))}
        {scope !== 'step_relation' ? (
          <div className="ies-flex" style={{ gap: 'var(--ies-space-1)', alignItems: 'center', marginLeft: 'var(--ies-space-2)' }}>
            <Input
              aria-label={zh ? '金额常数' : 'Monetary constant'}
              value={constVal}
              placeholder={zh ? `金额 (${currency})` : `Amount (${currency})`}
              style={{ width: 120 }}
              onChange={(e) => setConstVal(e.target.value)}
            />
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={!constVal.trim()}
              onClick={() => {
                if (!constVal.trim()) return
                onInsert(`${constVal.trim()} ${currency}`)
                setConstVal('')
              }}
            >
              {zh ? `插入 ${currency}` : `Insert ${currency}`}
            </Button>
          </div>
        ) : null}
      </div>

      {saleHint ? (
        <p className="ies-text-note" style={{ marginTop: 'var(--ies-space-1)', marginBottom: 0 }}>
          {zh
            ? '提示：售能收入自身记负值以抵减成本，求总成本最小时请用 "+" 连接。'
            : 'Note: Energy sale revenue is already negative to offset cost; join with "+" when minimizing total cost.'}
        </p>
      ) : null}
    </div>
  )
}
