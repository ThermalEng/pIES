/**
 * 建模画布自定义节点(ReactFlow Node，1.9.0 自包含原型节点)。
 *
 * 展示：本地化节点标题、设备实例名、存量/新增徽章、主容量；
 * 端口句柄直接从节点自身 `interfaces` 派生。
 */

import { memo, useMemo } from 'react'
import type { CSSProperties } from 'react'
import { Handle, Position } from '@xyflow/react'
import type { Node, NodeProps } from '@xyflow/react'

import type { EnergyCarrier } from '../../types'
import {
  capacityPropertyKey,
  carrierColor,
  derivePorts,
  formatCarrierLabel,
  handleId,
  localizedNodeTitle,
  propertyNumber,
} from './canvasModel'
import type { LocalDevice } from './canvasModel'
import { lt } from './text'
import { useI18n } from '../../i18n'
import { Icon } from '../../components/ui'

/** 节点 data(ReactFlow Node<DeviceNodeData, 'device'>)。 */
export type DeviceNodeData = {
  device: LocalDevice
  locale: 'zh' | 'en'
  onSelect: (deviceId: string) => void
}

const KIND_BADGE: Record<LocalDevice['kind'], { cls: string; icon: 'plus' | 'lock'; labelKey: string }> = {
  new: { cls: 'mp-node__kind--new', icon: 'plus', labelKey: 'node.kind_new' },
  existing: { cls: 'mp-node__kind--existing', icon: 'lock', labelKey: 'node.kind_existing' },
}

function handleStyle(index: number, count: number, side: 'in' | 'out'): CSSProperties {
  const top = count <= 1 ? 50 : 30 + (index * 55) / (count - 1)
  return side === 'in' ? { top: `${top}%`, left: -1 } : { top: `${top}%`, right: -1, left: 'auto' }
}

function PortHandles({ device }: { device: LocalDevice }) {
  const { t } = useI18n()
  const ports = useMemo(() => derivePorts(device), [device])
  const ins = ports.filter((p) => p.direction === 'in')
  const outs = ports.filter((p) => p.direction === 'out')
  const labelOf = (carrier: EnergyCarrier): string =>
    formatCarrierLabel(carrier, (key) => (key.startsWith('port.') ? lt(key) : t(key)))
  return (
    <>
      {ins.map((port, i) => {
        const label = labelOf(port.carrier)
        const hid = handleId(port.name, port.carrier, port.direction)
        return (
          <Handle
            key={hid}
            id={hid}
            type="target"
            position={Position.Left}
            className={`mp-handle mp-handle--${port.carrier}`}
            style={{ ...handleStyle(i, ins.length, 'in'), background: carrierColor(port.carrier) }}
            aria-label={`${label} ${lt('port.direction_in')}`}
            title={`${port.name}: ${label} (${lt('port.direction_in')})`}
          />
        )
      })}
      {outs.map((port, i) => {
        const label = labelOf(port.carrier)
        const hid = handleId(port.name, port.carrier, port.direction)
        return (
          <Handle
            key={hid}
            id={hid}
            type="source"
            position={Position.Right}
            className={`mp-handle mp-handle--${port.carrier}`}
            style={{ ...handleStyle(i, outs.length, 'out'), background: carrierColor(port.carrier) }}
            aria-label={`${label} ${lt('port.direction_out')}`}
            title={`${port.name}: ${label} (${lt('port.direction_out')})`}
          />
        )
      })}
    </>
  )
}

function DeviceNodeView({ data }: NodeProps<Node<DeviceNodeData, 'device'>>) {
  const { device, locale, onSelect } = data
  const { t } = useI18n()
  const titleLabel = localizedNodeTitle(device, locale)
  const kind = KIND_BADGE[device.kind]
  const capacityKey = useMemo(() => capacityPropertyKey(device.properties), [device.properties])
  const capacitySpec = capacityKey ? device.properties[capacityKey] : null
  const capacityValue = capacityKey ? propertyNumber(device.properties, capacityKey) : null
  const capacityUnit = capacitySpec?.unit ?? null
  const isCapacityUnset = capacitySpec !== null && capacitySpec !== undefined && capacitySpec.value === null

  return (
    <div
      className="mp-node"
      data-kind={device.kind}
      role="button"
      tabIndex={0}
      aria-label={`${titleLabel}: ${device.name}`}
      onClick={(event) => {
        event.stopPropagation()
        onSelect(device.id)
      }}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onSelect(device.id)
        }
      }}
    >
      <header className="mp-node__head">
        <span className="mp-node__name" title={titleLabel}>
          {titleLabel}
        </span>
        <span className={`mp-node__kind ${kind.cls}`} title={t('ies.modeling.kind')}>
          <Icon name={kind.icon} size={11} />
          {lt(kind.labelKey)}
        </span>
      </header>
      <div className="mp-node__type ies-mono" title={device.name}>{device.name}</div>
      <div className="mp-node__meta">
        <span
          className={`mp-node__capacity${isCapacityUnset ? ' mp-node__capacity--unset' : ''}`}
          title={lt('node.capacity')}
        >
          {capacityValue !== null
            ? `${t('ies.modeling.capacity')} ${capacityValue}${capacityUnit ? ` ${capacityUnit}` : ''}`
            : isCapacityUnset
              ? lt('node.capacity_unset')
              : lt('node.capacity_none')}
        </span>
      </div>
      <PortHandles device={device} />
    </div>
  )
}

export const DeviceNode = memo(DeviceNodeView)
