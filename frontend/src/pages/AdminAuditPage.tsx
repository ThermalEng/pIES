/**
 * 审计日志页(/admin/audit, 仅管理员, 只读)。
 *
 * 页面只组合 feature(hook + 面板); 权限由路由 RequireAdmin 与后端
 * CurrentAdmin 双重把关, 普通工程师无入口、直接访问被重定向。
 */

import { useI18n } from '../i18n'
import { AdminAuditPanel } from '../features/admin-audit'

export default function AdminAuditPage() {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  return (
    <div className="ies-admin-page ies-stack">
      <AdminAuditPanel
        title={t('ies.admin.audit')}
        subtitle={
          zh
            ? '按时间倒序记录系统关键操作、操作者身份与请求追溯标识（只读）。'
            : 'Chronological read-only log of system actions, actors, and trace identifiers.'
        }
      />
    </div>
  )
}
