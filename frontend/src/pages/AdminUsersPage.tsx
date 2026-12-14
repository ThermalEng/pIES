/**
 * 账号管理页(/admin/users,默认导出 AdminUsersPage, 仅管理员)。
 *
 * 能力(复用既有 API 与消息键):
 *   - 用户列表 + 停用/重新启用 + 删除账号
 *     (删除账号会级联删除该账号拥有的全部项目且不可恢复, 采用「预告→确认」两步:
 *      先显示受影响项目，管理员在弹窗确认后执行删除);
 *   - 重置密码: 管理员为用户签发临时密码(强制改密), 目标用户全部会话失效。
 */

import { useEffect, useState } from 'react'

import {
  deactivateUser,
  deleteUser,
  listUsers,
  previewUserDelete,
  reactivateUser,
  resetPassword as adminResetPassword,
} from '../features/admin'
import { errorMessage, useI18n } from '../i18n'
import { Alert, Badge, Button, Card, Dialog, FormField, Input, Table, TBody, TD, TH, THead, TR } from '../components/ui'
import type { AdminUserRow, UserDeletePreview } from '../types'

export default function AdminUsersPage() {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const roleLabel = (role: string) => {
    if (role === 'admin') return zh ? '管理员' : 'Admin'
    if (role === 'engineer') return zh ? '工程师' : 'Engineer'
    return role
  }

  const [users, setUsers] = useState<AdminUserRow[] | null>(null)
  const [usersError, setUsersError] = useState<string | null>(null)
  const [usersBusy, setUsersBusy] = useState(false)
  const [usersNotice, setUsersNotice] = useState<string | null>(null)

  // 预览受影响项目，供删除确认弹窗展示
  const [deletePreview, setDeletePreview] = useState<UserDeletePreview | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<AdminUserRow | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleteBusy, setDeleteBusy] = useState(false)

  // 重置密码对话框
  const [resetTarget, setResetTarget] = useState<AdminUserRow | null>(null)
  const [resetPassword, setResetPassword] = useState('')
  const [resetConfirm, setResetConfirm] = useState('')
  const [resetError, setResetError] = useState<string | null>(null)
  const [resetBusy, setResetBusy] = useState(false)
  // 重置成功后展示密码(要求复制/截图后确认)
  const [resetDone, setResetDone] = useState<{ username: string; password: string } | null>(null)
  const [resetCopied, setResetCopied] = useState(false)

  /** 渲染后端诊断文案(共享 errorMessage:ApiError 走 translateError,其余兜底)。 */
  const errorText = (err: unknown): string => errorMessage(err)

  const loadUsers = () => {
    setUsersBusy(true)
    setUsersError(null)
    listUsers({ limit: 200 })
      .then((page) => setUsers(page.items))
      .catch((err) => setUsersError(errorText(err)))
      .finally(() => setUsersBusy(false))
  }

  useEffect(() => {
    loadUsers()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /** 请求删除预告(0.2.0 B1): 返回将受影响项目清单, 展示在确认对话框。 */
  const handlePreviewDeleteUser = async (user: AdminUserRow) => {
    setDeleteTarget(user)
    setDeleteError(null)
    setDeletePreview(null)
    setDeleteBusy(true)
    try {
      const preview = await previewUserDelete(user.id)
      setDeletePreview(preview)
    } catch (err) {
      setDeleteError(errorText(err))
    } finally {
      setDeleteBusy(false)
    }
  }

  const handleDeleteUser = async () => {
    if (!deleteTarget || !deletePreview) return
    setDeleteBusy(true)
    setDeleteError(null)
    setUsersError(null)
    setUsersNotice(null)
    try {
      const result = await deleteUser(deleteTarget.id)
      setUsersNotice(t('ies.admin.user_deleted', { username: deleteTarget.username, count: result.deleted_projects }))
      setDeleteTarget(null)
      setDeletePreview(null)
      loadUsers()
    } catch (err) {
      setDeleteError(errorText(err))
    } finally {
      setDeleteBusy(false)
    }
  }

  const handleCancelDelete = () => {
    setDeleteTarget(null)
    setDeletePreview(null)
    setDeleteError(null)
  }

  const handleToggleUserStatus = async (user: AdminUserRow) => {
    setUsersBusy(true)
    setUsersError(null)
    setUsersNotice(null)
    try {
      if (user.status === 'disabled') {
        await reactivateUser(user.id)
        setUsersNotice(t('ies.admin.user_reactivated', { username: user.username }))
      } else {
        await deactivateUser(user.id)
        setUsersNotice(t('ies.admin.user_deactivated', { username: user.username }))
      }
      loadUsers()
    } catch (err) {
      setUsersError(errorText(err))
    } finally {
      setUsersBusy(false)
    }
  }

  const handleResetSubmit = async () => {
    const target = resetTarget
    if (!target) return
    if (!resetPassword || !resetConfirm) {
      setResetError(t('ies.auth.required'))
      return
    }
    if (resetPassword !== resetConfirm) {
      setResetError(t('ies.auth.password_mismatch'))
      return
    }
    setResetBusy(true)
    setResetError(null)
    try {
      await adminResetPassword(target.id, resetPassword)
      const donePassword = resetPassword
      setResetTarget(null)
      setResetPassword('')
      setResetConfirm('')
      setResetDone({ username: target.username, password: donePassword })
      setResetCopied(false)
      loadUsers()
    } catch (err) {
      setResetError(errorText(err))
    } finally {
      setResetBusy(false)
    }
  }

  const handleCancelReset = () => {
    setResetTarget(null)
    setResetPassword('')
    setResetConfirm('')
    setResetError(null)
  }
  const handleCloseResetDone = () => {
    setResetDone(null)
    setResetCopied(false)
  }
  const handleCopyResetPassword = async () => {
    if (!resetDone) return
    try {
      await navigator.clipboard.writeText(resetDone.password)
      setResetCopied(true)
    } catch {
      // 降级: 选中文本由用户手动复制
      setResetCopied(false)
    }
  }

  return (
    <div className="ies-page ies-admin-page ies-stack">
      <header className="ies-page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="ies-page-title">{t('ies.admin.accounts')}</h1>
          <p className="ies-page-subtitle">{t('ies.admin.delete_hint')}</p>
        </div>
        <Button variant="secondary" size="sm" onClick={loadUsers} loading={usersBusy}>
          {t('ies.common.refresh')}
        </Button>
      </header>

      {usersNotice ? (
        <Alert variant="success" title={usersNotice} closable onClose={() => setUsersNotice(null)} />
      ) : null}
      {usersError ? (
        <Alert variant="error" title={usersError} closable onClose={() => setUsersError(null)}>
          <Button variant="secondary" size="sm" onClick={loadUsers}>
            {t('ies.common.retry')}
          </Button>
        </Alert>
      ) : null}

      <Card
        title={t('ies.admin.users')}
        flush={users !== null}
        actions={users !== null ? <Badge label={String(users.length)} variant="neutral" /> : undefined}
      >
        {users === null && !usersError ? (
          <p role="status" className="ies-text-secondary">{t('ies.common.loading')}</p>
        ) : users !== null ? (
          <Table>
            <THead>
              <TR>
                <TH>{t('ies.admin.username')}</TH>
                <TH>{t('ies.admin.status')}</TH>
                <TH style={{ textAlign: 'right' }}>{t('ies.admin.project_count')}</TH>
                <TH>{t('ies.admin.roles')}</TH>
                <TH className="ies-th-right">{t('ies.admin.actions')}</TH>
              </TR>
            </THead>
            <TBody>
              {users.map((u) => (
                <TR key={u.id}>
                  <TD style={{ fontWeight: 600 }}>
                    {u.display_name}
                    {u.display_name !== u.username ? (
                      <span className="ies-mono ies-text-note" style={{ fontWeight: 400 }}> ({u.username})</span>
                    ) : null}
                  </TD>
                  <TD className="ies-col-nowrap">
                    <Badge
                      label={
                        u.status === 'active'
                          ? t('ies.admin.status_active')
                          : u.status === 'disabled'
                            ? t('ies.admin.status_disabled')
                            : t('ies.admin.status_locked')
                      }
                      variant={
                        u.status === 'active'
                          ? 'success'
                          : u.status === 'disabled'
                            ? 'neutral'
                            : 'warning'
                      }
                      icon={u.status === 'active' ? 'check' : u.status === 'disabled' ? 'minus' : 'warning'}
                    />
                  </TD>
                  <TD align="right" className="ies-num">{u.project_count}</TD>
                  <TD className="ies-col-nowrap">
                    <Badge label={roleLabel(u.role)} variant="neutral" size="sm" />
                  </TD>
                  <TD align="right" className="ies-col-nowrap">
                    {u.role === 'admin' ? (
                      <span className="ies-text-note">—</span>
                    ) : (
                      <div className="ies-table__actions">
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={usersBusy}
                          onClick={() => void handleToggleUserStatus(u)}
                        >
                          {u.status === 'disabled' ? t('ies.admin.enable_user') : t('ies.admin.disable_user')}
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={usersBusy}
                          onClick={() => {
                            setResetTarget(u)
                            setResetPassword('')
                            setResetConfirm('')
                            setResetError(null)
                          }}
                        >
                          {t('ies.admin.reset_password')}
                        </Button>
                        <Button
                          variant="danger-outline"
                          size="sm"
                          disabled={usersBusy}
                          onClick={() => void handlePreviewDeleteUser(u)}
                        >
                          {t('ies.admin.delete_user')}
                        </Button>
                      </div>
                    )}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        ) : null}
      </Card>

      {/* 重置密码(管理员): 签发临时密码, 目标用户全部会话失效, 下次登录须改密 */}
      <Dialog
        open={resetTarget !== null}
        onClose={handleCancelReset}
        title={t('ies.admin.reset_password')}
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={handleCancelReset} disabled={resetBusy}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="primary" loading={resetBusy} onClick={() => void handleResetSubmit()}>
              {t('ies.admin.reset_password')}
            </Button>
          </>
        }
      >
        <Alert variant="warning">{t('ies.admin.reset_scope', { username: resetTarget?.username ?? '' })}</Alert>
        <FormField label={t('ies.auth.new_password')} htmlFor="au-reset-new" required>
          <Input
            id="au-reset-new"
            type="password"
            value={resetPassword}
            autoComplete="new-password"
            invalid={!!resetError}
            onChange={(event) => {
              setResetPassword(event.target.value)
              setResetError(null)
            }}
          />
        </FormField>
        <FormField label={t('ies.auth.confirm_password')} htmlFor="au-reset-confirm" required>
          <Input
            id="au-reset-confirm"
            type="password"
            value={resetConfirm}
            autoComplete="new-password"
            invalid={!!resetError}
            onChange={(event) => {
              setResetConfirm(event.target.value)
              setResetError(null)
            }}
          />
        </FormField>
        {resetError ? <Alert variant="error" title={resetError} closable onClose={() => setResetError(null)} /> : null}
      </Dialog>

      {/* 重置成功后展示新密码(要求复制/截图后确认, 仅显示一次) */}
      <Dialog
        open={resetDone !== null}
        onClose={handleCloseResetDone}
        title={t('ies.admin.reset_done_title')}
        size="sm"
        footer={
          <Button variant="primary" onClick={handleCloseResetDone}>
            {t('ies.admin.reset_done_confirm')}
          </Button>
        }
      >
        {resetDone ? (
          <>
            <Alert variant="success">{t('ies.admin.reset_done_desc', { username: resetDone.username })}</Alert>
            <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center', margin: 'var(--ies-space-3) 0' }}>
              <code className="ies-mono" style={{ fontSize: '1.1em', padding: 'var(--ies-space-2)', background: 'var(--ies-color-surface-2)', border: '1px solid var(--ies-color-border)', borderRadius: 'var(--ies-radius-sm)', flex: 1, wordBreak: 'break-all' }}>
                {resetDone.password}
              </code>
              <Button variant="secondary" size="sm" onClick={() => void handleCopyResetPassword()}>
                {resetCopied ? t('ies.admin.reset_copied') : t('ies.admin.reset_copy')}
              </Button>
            </div>
            <p className="ies-form-message">{t('ies.admin.reset_done_hint')}</p>
          </>
        ) : null}
      </Dialog>

      {/* 删除账号确认：先展示受影响项目 */}
      <Dialog
        open={deleteTarget !== null}
        onClose={handleCancelDelete}
        title={t('ies.admin.delete_user')}
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={handleCancelDelete} disabled={deleteBusy}>
              {t('ies.common.cancel')}
            </Button>
            <Button
              variant="danger"
              loading={deleteBusy}
              disabled={!deletePreview}
              onClick={() => void handleDeleteUser()}
            >
              {t('ies.admin.delete_confirm')}
            </Button>
          </>
        }
      >
        <Alert variant="error">
          {t('ies.admin.delete_scope', { username: deleteTarget?.username ?? '' })}
        </Alert>
        {deleteError ? (
          <Alert variant="error" title={deleteError} closable onClose={() => setDeleteError(null)} />
        ) : null}
        {deletePreview === null && !deleteError ? (
          <p>{t('ies.common.loading')}</p>
        ) : deletePreview !== null ? (
          <div className="ies-config-section">
            <h4 className="ies-config-section-title">
              {t('ies.admin.delete_preview', { count: deletePreview.project_count })}
            </h4>
            {deletePreview.projects.length === 0 ? (
              <p className="ies-form-message">{t('ies.admin.delete_preview_none')}</p>
            ) : (
              <Table>
                <THead>
                  <TR>
                    <TH>{t('ies.admin.project_name')}</TH>
                    <TH>{t('ies.admin.project_id')}</TH>
                  </TR>
                </THead>
                <TBody>
                  {deletePreview.projects.map((p) => (
                    <TR key={p.id}>
                      <TD>{p.name}</TD>
                      <TD>
                        <span className="ies-mono">{p.id}</span>
                      </TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            )}
          </div>
        ) : null}
      </Dialog>
    </div>
  )
}
