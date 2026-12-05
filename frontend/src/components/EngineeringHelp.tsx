import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { KeyboardEvent, MouseEvent, ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { useI18n } from '../i18n'
import type { EngineeringLocale, EngineeringSemantics, LocalizedEngineeringText } from '../types'
import './engineering-help.css'

const OPEN_EVENT = 'ies:engineering-help-open'

export function engineeringText(text: LocalizedEngineeringText | undefined, locale: 'zh' | 'en'): string | undefined {
  const key: EngineeringLocale = locale === 'zh' ? 'zh-CN' : 'en-US'
  return text?.[key] ?? text?.[key === 'zh-CN' ? 'en-US' : 'zh-CN']
}

export function hasEngineeringGuidance(semantics: EngineeringSemantics | undefined, locale: 'zh' | 'en'): boolean {
  if (!semantics) return false
  if (
    engineeringText(semantics.description, locale)
    || engineeringText(semantics.impact, locale)
    || engineeringText(semantics.direction, locale)
    || engineeringText(semantics.basis, locale)
    || engineeringText(semantics.example, locale)
  ) {
    return true
  }
  return Boolean(semantics.options && Object.keys(semantics.options).length > 0)
}

interface PopoverPos {
  top: number
  left: number
  maxHeight: number
  placement: 'bottom' | 'top'
}

export interface EngineeringHelpProps {
  /** 参数或字段技术名/展示名（用于浮层标题与测试定位）。 */
  name: string
  semantics?: EngineeringSemantics
  /** 当前选中的枚举值，用于在浮层选项列表中高亮显示。 */
  activeOption?: string
  /** 作为触发区的文本或元素；省略时直接显示 name。 */
  children?: ReactNode
}

/**
 * 面向能源专业技术人员的无问号工程说明浮层：
 * - 鼠标悬停（hover）、键盘聚焦（Tab）或点击字段/选项本身即弹出，不额外堆砌 `?` 按钮；
 * - 通过 Portal + viewport 定位避免在侧栏/弹窗内裁切，支持 Esc 与空白处点击关闭；
 * - 严格按「精确定义（学术/规范口径）+ 工程影响与选用说明 + 枚举选项逐项说明」双层呈现。
 */
export function EngineeringHelp({ name, semantics, activeOption, children }: EngineeringHelpProps) {
  const { locale } = useI18n()
  const popoverId = useId()
  const triggerRef = useRef<HTMLSpanElement | null>(null)
  const popoverRef = useRef<HTMLDivElement | null>(null)
  const closeTimerRef = useRef<number | null>(null)
  const escapeDismissedAtRef = useRef(0)
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const [pos, setPos] = useState<PopoverPos>({ top: 0, left: 0, maxHeight: 448, placement: 'bottom' })

  const hasContent = hasEngineeringGuidance(semantics, locale)

  const clearCloseTimer = useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current)
      closeTimerRef.current = null
    }
  }, [])

  const openPopover = useCallback((pin = false) => {
    clearCloseTimer()
    setOpen(true)
    if (pin) setPinned(true)
    window.dispatchEvent(new CustomEvent(OPEN_EVENT, { detail: popoverId }))
  }, [clearCloseTimer, popoverId])

  const closePopover = useCallback((byEscape = false) => {
    clearCloseTimer()
    if (byEscape) escapeDismissedAtRef.current = Date.now()
    setOpen(false)
    setPinned(false)
  }, [clearCloseTimer])

  const scheduleClose = useCallback(() => {
    if (pinned) return
    clearCloseTimer()
    closeTimerRef.current = window.setTimeout(() => {
      setOpen(false)
      closeTimerRef.current = null
    }, 150)
  }, [clearCloseTimer, pinned])

  useEffect(() => () => clearCloseTimer(), [clearCloseTimer])

  useEffect(() => {
    const onOtherOpen = (event: Event) => {
      const detail = (event as CustomEvent<string>).detail
      if (detail !== popoverId) closePopover()
    }
    window.addEventListener(OPEN_EVENT, onOtherOpen)
    return () => window.removeEventListener(OPEN_EVENT, onOtherOpen)
  }, [closePopover, popoverId])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') closePopover(true)
    }
    const onPointerDown = (event: globalThis.MouseEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) return
      closePopover()
    }
    window.addEventListener('keydown', onKeyDown)
    document.addEventListener('mousedown', onPointerDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('mousedown', onPointerDown)
    }
  }, [closePopover, open])

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current
    if (!trigger) return
    const rect = trigger.getBoundingClientRect()
    const controlEl = trigger.closest('.ies-form-field')?.querySelector('.ies-form-control')
    const anchorBottom = controlEl
      ? Math.max(rect.bottom, controlEl.getBoundingClientRect().bottom)
      : rect.bottom
    const cardWidth = popoverRef.current?.offsetWidth ?? 360
    const margin = 12
    const gap = 8
    const spaceBelowControl = Math.max(0, window.innerHeight - anchorBottom - gap - margin)
    const spaceAbove = Math.max(0, rect.top - gap - margin)
    const cssCap = Math.min(window.innerHeight * 0.72, 448)
    const measuredHeight = popoverRef.current?.scrollHeight ?? 240
    const desiredHeight = Math.min(measuredHeight, cssCap)
    // 优先展开在关联控件下方(不遮页头也不遮聚焦控件); 下方空间不足时取实际更大侧, 并严守视口边界
    const placement: 'bottom' | 'top' =
      spaceBelowControl >= Math.min(desiredHeight, 180)
        ? 'bottom'
        : spaceAbove >= spaceBelowControl
          ? 'top'
          : 'bottom'
    const bottomAnchor = placement === 'bottom' && spaceBelowControl < 120 ? rect.bottom : anchorBottom
    const available =
      placement === 'bottom'
        ? Math.max(0, window.innerHeight - bottomAnchor - gap - margin)
        : spaceAbove
    const maxHeight = Math.max(80, Math.min(cssCap, available || window.innerHeight - margin * 2))
    const effectiveHeight = Math.min(measuredHeight, maxHeight)
    const rawTop =
      placement === 'bottom'
        ? bottomAnchor + gap
        : rect.top - effectiveHeight - gap
    const maxTop = Math.max(margin, window.innerHeight - effectiveHeight - margin)
    const top = Math.min(Math.max(margin, rawTop), maxTop)
    const left = Math.min(Math.max(margin, rect.left), Math.max(margin, window.innerWidth - cardWidth - margin))
    setPos({ top, left, maxHeight, placement })
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
    window.addEventListener('scroll', updatePosition, true)
    window.addEventListener('resize', updatePosition)
    return () => {
      window.removeEventListener('scroll', updatePosition, true)
      window.removeEventListener('resize', updatePosition)
    }
  }, [open, updatePosition])

  if (!hasContent) {
    return <>{children ?? name}</>
  }

  const title = engineeringText(semantics?.label, locale) ?? name
  const description = engineeringText(semantics?.description, locale)
  const direction = engineeringText(semantics?.direction, locale)
  const basis = engineeringText(semantics?.basis, locale)
  const impact = engineeringText(semantics?.impact, locale)
  const example = engineeringText(semantics?.example, locale)
  const optionEntries = semantics?.options ? Object.entries(semantics.options) : []

  const handleClick = (event: MouseEvent<HTMLSpanElement>) => {
    // Allow label click to toggle pinning without breaking normal input focus.
    if (event.detail > 0) {
      if (pinned) closePopover()
      else openPopover(true)
    }
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLSpanElement>) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      if (open && pinned) closePopover()
      else openPopover(true)
    } else if (event.key === 'Escape') {
      closePopover(true)
    }
  }

  const popover = open && typeof document !== 'undefined'
    ? createPortal(
      <div
        ref={popoverRef}
        id={popoverId}
        role="tooltip"
        className={`ies-engineering-help__popover ies-engineering-help__popover--${pos.placement}`}
        style={{ top: pos.top, left: pos.left, maxHeight: pos.maxHeight }}
        onMouseEnter={clearCloseTimer}
        onMouseLeave={scheduleClose}
      >
        <div className="ies-engineering-help__header">
          <span className="ies-engineering-help__title">{title}</span>
          {title !== name ? <code className="ies-engineering-help__code">{name}</code> : null}
        </div>

        {(description || direction || basis) ? (
          <div className="ies-engineering-help__section">
            <div className="ies-engineering-help__section-title">
              {locale === 'zh' ? '精确定义' : 'Definition'}
            </div>
            {description ? <p className="ies-engineering-help__body">{description}</p> : null}
            {direction ? (
              <p className="ies-engineering-help__meta">
                <strong>{locale === 'zh' ? '正负方向：' : 'Sign / direction: '}</strong>
                {direction}
              </p>
            ) : null}
            {basis ? (
              <p className="ies-engineering-help__meta">
                <strong>{locale === 'zh' ? '计算口径：' : 'Basis: '}</strong>
                {basis}
              </p>
            ) : null}
          </div>
        ) : null}

        {(impact || example) ? (
          <div className="ies-engineering-help__section ies-engineering-help__section--impact">
            <div className="ies-engineering-help__section-title">
              {locale === 'zh' ? '工程影响与选用' : 'Engineering Impact'}
            </div>
            {impact ? <p className="ies-engineering-help__body">{impact}</p> : null}
            {example ? <p className="ies-engineering-help__example">{example}</p> : null}
          </div>
        ) : null}

        {optionEntries.length > 0 ? (
          <div className="ies-engineering-help__section ies-engineering-help__options">
            <div className="ies-engineering-help__section-title">
              {locale === 'zh' ? '选项说明' : 'Options'}
            </div>
            <ul className="ies-engineering-help__option-list">
              {optionEntries.map(([optKey, optSem]) => {
                const optLabel = engineeringText(optSem.label, locale)
                const optDesc = engineeringText(optSem.description, locale)
                const optImpact = engineeringText(optSem.impact, locale)
                const isSelected = Boolean(activeOption && activeOption === optKey)
                return (
                  <li
                    key={optKey}
                    className={`ies-engineering-help__option-item ${isSelected ? 'ies-engineering-help__option-item--active' : ''}`}
                  >
                    <div className="ies-engineering-help__option-head">
                      <code>{optKey}</code>
                      {optLabel ? <span>{optLabel}</span> : null}
                    </div>
                    {optDesc ? <p className="ies-engineering-help__option-desc">{optDesc}</p> : null}
                    {optImpact ? <p className="ies-engineering-help__option-impact">{optImpact}</p> : null}
                  </li>
                )
              })}
            </ul>
          </div>
        ) : null}
      </div>,
      document.body,
    )
    : null

  return (
    <>
      <span
        ref={triggerRef}
        className="ies-engineering-help__trigger"
        tabIndex={0}
        aria-describedby={open ? popoverId : undefined}
        data-engineering-help={name}
        onMouseEnter={() => {
          if (Date.now() - escapeDismissedAtRef.current < 300) return
          openPopover(false)
        }}
        onMouseLeave={scheduleClose}
        onFocus={() => openPopover(false)}
        onBlur={(event) => {
          const next = event.relatedTarget as Node | null
          if (next && popoverRef.current?.contains(next)) return
          if (!pinned) closePopover()
        }}
        onClick={handleClick}
        onKeyDown={handleKeyDown}
      >
        {children ?? name}
      </span>
      {popover}
    </>
  )
}
