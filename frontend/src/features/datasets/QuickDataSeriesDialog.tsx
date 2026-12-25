/** 居中双选项快速添加数据序列弹窗（上传完整周期数据 / 生成数据序列）。 */

import type { CSSProperties } from 'react'

import { Button, Dialog, Icon } from '../../components/ui'
import { useI18n } from '../../i18n'

export interface QuickDataSeriesDialogProps {
  open: boolean
  onClose: () => void
  onChooseUpload: () => void
  onChooseGenerate: () => void
}

const OPTION_CARD_STYLE: CSSProperties = {
  display: 'flex',
  alignItems: 'flex-start',
  gap: '12px',
  width: '100%',
  padding: '14px 16px',
  borderRadius: '8px',
  border: '1px solid var(--ies-color-border-strong)',
  background: 'var(--ies-color-surface-2)',
  color: 'var(--ies-color-text)',
  textAlign: 'left',
  cursor: 'pointer',
}

const OPTION_ICON_STYLE: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  width: '32px',
  height: '32px',
  borderRadius: '6px',
  background: 'var(--ies-color-surface)',
  border: '1px solid var(--ies-color-border)',
  flexShrink: 0,
  marginTop: '2px',
}

export function QuickDataSeriesDialog({
  open,
  onClose,
  onChooseUpload,
  onChooseGenerate,
}: QuickDataSeriesDialogProps) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={zh ? '添加数据序列' : 'Add data series'}
      size="sm"
      footer={
        <Button variant="secondary" onClick={onClose}>
          {t('ies.common.cancel')}
        </Button>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <button
          type="button"
          data-testid="quick-data-option-upload"
          style={OPTION_CARD_STYLE}
          onClick={onChooseUpload}
        >
          <span style={OPTION_ICON_STYLE} aria-hidden="true">
            <Icon name="upload" size={16} />
          </span>
          <span style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <strong style={{ fontSize: 'var(--ies-fs-md, 0.95rem)' }}>
              {zh ? '上传完整周期数据' : 'Upload full-horizon data'}
            </strong>
            <span style={{ fontSize: 'var(--ies-fs-xs, 0.8rem)', color: 'var(--ies-color-text-secondary)' }}>
              {zh
                ? '上传覆盖完整运营周期的 ies.device-data CSV 文件（支持设备数据与价格序列）。'
                : 'Upload a full-horizon ies.device-data CSV file (for device or price series).'}
            </span>
          </span>
        </button>

        <button
          type="button"
          data-testid="quick-data-option-generate"
          style={OPTION_CARD_STYLE}
          onClick={onChooseGenerate}
        >
          <span style={OPTION_ICON_STYLE} aria-hidden="true">
            <Icon name="plus" size={16} />
          </span>
          <span style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <strong style={{ fontSize: 'var(--ies-fs-md, 0.95rem)' }}>
              {zh ? '生成数据序列' : 'Generate data series'}
            </strong>
            <span style={{ fontSize: 'var(--ies-fs-xs, 0.8rem)', color: 'var(--ies-color-text-secondary)' }}>
              {zh
                ? '通过数据生成器插件按参数或上游数据生成全周期序列，保存后自动生成并刷新下拉选项。'
                : 'Generate a full-horizon series using a data generator plugin and refresh options automatically.'}
            </span>
          </span>
        </button>
      </div>
    </Dialog>
  )
}
