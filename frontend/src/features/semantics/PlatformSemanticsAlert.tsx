import { Alert } from '../../components/ui'
import { useI18n } from '../../i18n'

/**
 * Non-blocking warning when `/api/deployment/semantics` fails to load.
 * Keeps form editing usable while surfacing missing engineering guidance explicitly.
 */
export function PlatformSemanticsAlert({ error }: { error: string | null }) {
  const { locale } = useI18n()
  if (!error) return null
  return (
    <Alert
      variant="warning"
      title={
        locale === 'zh'
          ? '工程参数说明加载失败（仍可正常编辑与保存）'
          : 'Failed to load engineering parameter guidance (form editing remains available)'
      }
    >
      {error}
    </Alert>
  )
}
