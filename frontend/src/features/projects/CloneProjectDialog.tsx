/**
 * 轻量克隆项目确认/命名弹窗(项目列表与工作台头共用)。
 *
 * 预填默认名称("<原名> (副本)" / "<name> (Copy)"), 支持用户自定义名称;
 * 克隆失败时在弹窗内直接展示后端错误信封, 方便用户就地修正名称重试。
 */

import { useEffect, useState } from 'react'

import { Alert, Button, Dialog, FormField, Input } from '../../components/ui'
import { translateError, useI18n } from '../../i18n'
import { ApiError } from '../../types'
import type { Project } from '../../types'
import { cloneProject } from './api'
import { resolveCloneSubmitInput } from './mappers'

export interface CloneProjectDialogProps {
  project: Pick<Project, 'id' | 'name'> | null
  onClose: () => void
  /** 仅克隆(不立即跳转)成功后的回调, 通常用于复制本地布局、刷新列表与提示。 */
  onCloned?: (cloned: Project, sourceProjectId: number) => Promise<void> | void
  /** 克隆并打开新项目时的回调。 */
  onOpenProject?: (projectId: number, sourceProjectId: number) => void
}

export function CloneProjectDialog({
  project,
  onClose,
  onCloned,
  onOpenProject,
}: CloneProjectDialogProps) {
  const { t } = useI18n()
  const [name, setName] = useState('')
  const [defaultName, setDefaultName] = useState('')
  const [nameError, setNameError] = useState<string | null>(null)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState<'stay' | 'open' | null>(null)

  useEffect(() => {
    if (!project) return
    const prefill = t('ies.project.clone_default_name', { name: project.name })
    setDefaultName(prefill)
    setName(prefill)
    setNameError(null)
    setSubmitError(null)
    setSubmitting(null)
  }, [project, t])

  const submit = async (openAfter: boolean) => {
    if (!project || submitting) return
    const trimmed = name.trim()
    if (!trimmed) {
      setNameError(t('ies.project.name_required'))
      return
    }
    setNameError(null)
    setSubmitError(null)
    setSubmitting(openAfter ? 'open' : 'stay')
    try {
      const sourceProjectId = project.id
      const input = resolveCloneSubmitInput(trimmed, defaultName)
      const cloned = await cloneProject(sourceProjectId, input)
      if (openAfter && onOpenProject) {
        onOpenProject(cloned.id, sourceProjectId)
      } else {
        onClose()
        await onCloned?.(cloned, sourceProjectId)
      }
    } catch (err) {
      setSubmitError(translateError(err as ApiError))
    } finally {
      setSubmitting(null)
    }
  }

  const canStay = Boolean(onCloned)
  const canOpen = Boolean(onOpenProject)
  const defaultOpenAfter = !canStay && canOpen

  return (
    <Dialog
      open={project !== null}
      onClose={() => {
        if (!submitting) onClose()
      }}
      title={t('ies.project.clone_title')}
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={submitting !== null}>
            {t('ies.common.cancel')}
          </Button>
          {canOpen && canStay ? (
            <Button
              variant="secondary"
              loading={submitting === 'open'}
              disabled={submitting !== null}
              onClick={() => void submit(true)}
            >
              {t('ies.project.clone_and_open')}
            </Button>
          ) : null}
          <Button
            variant="primary"
            loading={submitting === (defaultOpenAfter ? 'open' : 'stay')}
            disabled={submitting !== null}
            onClick={() => void submit(defaultOpenAfter)}
          >
            {defaultOpenAfter ? t('ies.project.clone_and_open') : t('ies.project.clone_confirm_btn')}
          </Button>
        </>
      }
    >
      <div className="ies-stack">
        <Alert variant="info">{t('ies.project.clone_hint')}</Alert>
        {submitError ? (
          <Alert variant="error" closable onClose={() => setSubmitError(null)}>
            {submitError}
          </Alert>
        ) : null}
        <FormField label={t('ies.common.name')} htmlFor="pp-clone-name" required error={nameError}>
          <Input
            id="pp-clone-name"
            value={name}
            placeholder={t('ies.project.name_placeholder')}
            invalid={!!nameError}
            onChange={(event) => {
              setName(event.target.value)
              if (nameError) setNameError(null)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void submit(defaultOpenAfter)
            }}
          />
        </FormField>
      </div>
    </Dialog>
  )
}
