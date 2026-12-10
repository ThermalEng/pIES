/**
 * 帮助中心(FE-DOC-01: manual/ 唯一正文来源)。
 *
 * - 静态可读: 不依赖登录/项目数据/后端; 内容来自构建期生成的
 *   /help/manifest.json(仓库 manual/ 编译产物);
 * - 路由 /help/*: /help 与 /help/:lang/:pageId(深链接可直接打开并刷新恢复);
 * - 桌面端树形侧栏(使用者指南/开发者指南/更新日志三个一级节点), 移动端可展开目录;
 * - Markdown 渲染: 标题/段落/列表/表格/引用/链接/行内代码/fenced code block;
 *   使用 React JSX 安全渲染(不注入原始 HTML), 内部链接使用客户端路由;
 * - 标题锚点、前后页、当前节点高亮(aria-current)、键盘焦点完整;
 * - 当前语言无对应章节时明确提示可用语言, 不把中文静默冒充英文版本。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'

import { useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import { Icon } from '../components/ui'

/** 构建期生成的帮助中心 manifest(public/help/manifest.json)。 */
export interface HelpManifest {
  appVersion: string
  generatedAt: string
  locales: string[]
  trees: Record<string, HelpNode[]>
  pages: Record<string, HelpPage>
}

export interface HelpNode {
  title: string
  path: string
  children: HelpNode[]
}

export interface HelpPage {
  title: string
  path: string
  content: string
  updatedAt: string
}

/** 章节 id / 语言解析 / 占位插值 / Markdown 解析: 见 lib/helpMarkdown.ts。 */
import {
  interpolate,
  pageIdFromPath,
  resolveLocale,
  splitBlocks,
} from '../lib/helpMarkdown'
import type { Block } from '../lib/helpMarkdown'

/** 递归渲染目录树节点。 */
function TreeNode({
  node,
  locale,
  current,
  onNavigate,
}: {
  node: HelpNode
  locale: string
  current: string
  onNavigate: () => void
}) {
  const id = pageIdFromPath(node.path)
  const isActive = id === current
  return (
    <li className="ies-help__nav-item">
      <Link
        to={`/help/${locale}/${id}`}
        className="ies-help__nav-link"
        aria-current={isActive ? 'page' : undefined}
        onClick={onNavigate}
      >
        {node.title}
      </Link>
      {node.children.length > 0 && (
        <ul className="ies-help__nav-list">
          {node.children.map((child, i) => (
            <TreeNode key={i} node={child} locale={locale} current={current} onNavigate={onNavigate} />
          ))}
        </ul>
      )}
    </li>
  )
}

/** 单行内联标记(代码/强调/链接)。locale 用于内部 .md 链接 → 章节路由。 */
function renderInline(text: string, key: number, locale: string): ReactNode {
  // 行内代码(最优先, 内容原样)
  const codeRe = /`([^`]+)`/
  const mCode = codeRe.exec(text)
  if (mCode) {
    return (
      <span key={key}>
        {renderInline(text.slice(0, mCode.index), key * 10 + 1, locale)}
        <code className="ies-help__code-inline">{mCode[1]}</code>
        {renderInline(text.slice(mCode.index + mCode[0].length), key * 10 + 2, locale)}
      </span>
    )
  }
  // 链接 [text](href)
  const mLink = /\[([^\]]+)\]\(([^)\s]+)\)/.exec(text)
  if (mLink) {
    const rawHref = mLink[2].trim()
    let href: string | null = null
    if (/\.md(#.*)?$/.test(rawHref) && !/^(https?:|mailto:)/i.test(rawHref)) {
      const id = rawHref.replace(/\.md(#.*)?$/, '').split('/').pop() || ''
      href = id ? `/help/${locale}/${id}` : null
    } else {
      href = rawHref || null
    }
    return (
      <span key={key}>
        {renderInline(text.slice(0, mLink.index), key * 10 + 1, locale)}
        {href ? (
          href.startsWith('/help') ? (
            <Link to={href} className="ies-help__link">
              {mLink[1]}
            </Link>
          ) : (
            <a
              href={href}
              className="ies-help__link"
              rel={/^https?:/i.test(href) ? 'noopener noreferrer' : undefined}
              target={/^https?:/i.test(href) ? '_blank' : undefined}
            >
              {mLink[1]}
            </a>
          )
        ) : (
          <span className="ies-help__link-invalid">{mLink[1]}</span>
        )}
        {renderInline(text.slice(mLink.index + mLink[0].length), key * 10 + 2, locale)}
      </span>
    )
  }
  // 粗体 **text** / 强调 *text*
  const mStrong = /\*\*([^*]+)\*\*/.exec(text)
  if (mStrong) {
    return (
      <span key={key}>
        {renderInline(text.slice(0, mStrong.index), key * 10 + 1, locale)}
        <strong>{mStrong[1]}</strong>
        {renderInline(text.slice(mStrong.index + mStrong[0].length), key * 10 + 2, locale)}
      </span>
    )
  }
  return <span key={key}>{text}</span>
}

/** 生成标题锚点 ID（稳定且避免重名）。 */
function headingAnchorId(index: number): string {
  return `help-sec-${index}`
}

/** Markdown 块渲染器(标题/段落/列表/表格/引用/代码块)。
 *
 * locale 用于把相对 .md 内部链接解析为 /help/{locale}/{pageId} 客户端路由
 * (FE-DOC-01 §12.3); 跳过正文首行与页面标题重复的 # H1，保持全页唯一 H1。
 */
function MarkdownContent({ blocks, locale }: { blocks: Block[]; locale: string }) {
  return (
    <div className="ies-help__markdown">
      {blocks.map((block, i) => (
        <MarkdownBlock key={i} block={block} index={i} locale={locale} />
      ))}
    </div>
  )
}

/** 渲染单个块。 */
function MarkdownBlock({ block, index, locale }: { block: Block; index: number; locale: string }) {
  switch (block.type) {
    case 'h1':
      return <h2 id={headingAnchorId(index)} className="ies-help__h2">{renderInline(block.raw, 0, locale)}</h2>
    case 'h2':
      return <h2 id={headingAnchorId(index)} className="ies-help__h2">{renderInline(block.raw, 0, locale)}</h2>
    case 'h3':
      return <h3 id={headingAnchorId(index)} className="ies-help__h3">{renderInline(block.raw, 0, locale)}</h3>
    case 'h4':
      return <h4 className="ies-help__h4">{renderInline(block.raw, 0, locale)}</h4>
    case 'h5':
    case 'h6':
      return <h5 className="ies-help__h5">{renderInline(block.raw, 0, locale)}</h5>
    case 'p':
      return <p className="ies-help__p">{renderInline(block.raw, 0, locale)}</p>
    case 'ul':
      return (
        <ul className="ies-help__ul">
          {block.raw.split('\n').map((item, i) => (
            <li key={i}>{renderInline(item, i, locale)}</li>
          ))}
        </ul>
      )
    case 'ol':
      return (
        <ol className="ies-help__ol">
          {block.raw.split('\n').map((item, i) => (
            <li key={i}>{renderInline(item, i, locale)}</li>
          ))}
        </ol>
      )
    case 'blockquote':
      return (
        <blockquote className="ies-help__blockquote">{renderInline(block.raw, 0, locale)}</blockquote>
      )
    case 'table': {
      const rows = block.raw
        .split('\n')
        .filter((l) => l.trim() && !/^\s*\|?[\s:|-]+\|?\s*$/.test(l))
        .map((l) => l.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map((c) => c.trim()))
      if (rows.length < 2) return null
      const [head, ...body] = rows
      return (
        <div className="ies-help__table-wrap">
          <table className="ies-help__table">
            <thead>
              <tr>
                {head.map((h, i) => (
                  <th key={i} scope="col">
                    {renderInline(h, i, locale)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {body.map((row, i) => (
                <tr key={i}>
                  {row.map((cell, j) => (
                    <td key={j}>{renderInline(cell, j, locale)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
    }
    case 'code': {
      const [, ...body] = block.raw.split('\n')
      // 去除末尾 closing fence(```)行; raw 以 ``` 开头并以 ``` 结束
      const lines = body.filter((l, idx) => idx < body.length - 1 || !/^\s*```\s*$/.test(l))
      return (
        <pre className="ies-help__code">
          <code>{lines.join('\n')}</code>
        </pre>
      )
    }
    case 'hr':
      return <hr className="ies-help__hr" />
  }
}

/** 帮助中心页(默认导出, App.tsx 惰性加载)。 */
export default function HelpPage() {
  const { t, locale } = useI18n()
  const { lang, pageId } = useParams<{ lang?: string; pageId?: string }>()
  const navigate = useNavigate()
  const prevLocaleRef = useRef(locale)
  const [manifest, setManifest] = useState<HelpManifest | null>(null)
  const [navOpen, setNavOpen] = useState(false)
  const [activeTocId, setActiveTocId] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState('')

  useEffect(() => {
    let alive = true
    fetch('/help/manifest.json', { cache: 'no-cache' })
      .then((res) => {
        if (!res.ok) throw new Error(`manifest 加载失败: ${res.status}`)
        return res.json() as Promise<HelpManifest>
      })
      .then((m) => {
        if (alive) setManifest(m)
      })
      .catch((err) => {
        if (alive) setManifest(null)
        console.error('[help] manifest 加载失败:', err)
      })
    return () => {
      alive = false
    }
  }, [])

  // 顶部切换界面语言时同步切换当前帮助章节 URL 的 locale，同时保留直接访问深链接时的显式 URL 语言
  useEffect(() => {
    if (!manifest) return
    if (prevLocaleRef.current === locale) return
    prevLocaleRef.current = locale
    if (!lang) return
    const targetLocale = resolveLocale(manifest.locales, locale)
    if (!targetLocale || targetLocale === lang) return
    navigate(pageId ? `/help/${targetLocale}/${pageId}` : `/help/${targetLocale}`, { replace: true })
  }, [locale, manifest, lang, pageId, navigate])

  // 语言解析: URL 显式 locale → 界面语言 → 可用语言优先
  const currentLocale = useMemo(() => {
    if (!manifest) return null
    if (lang && manifest.locales.includes(lang)) return lang
    return resolveLocale(manifest.locales, locale)
  }, [manifest, lang, locale])

  // 当前章节 id: URL pageId → 语言内存在 → 指南 README → 首个章节
  const tree = manifest && currentLocale ? manifest.trees[currentLocale] : null
  const flatPages = useMemo(() => {
    const out: string[] = []
    const walk = (nodes: HelpNode[]) => {
      for (const n of nodes) {
        out.push(pageIdFromPath(n.path))
        if (n.children.length) walk(n.children)
      }
    }
    if (tree) walk(tree)
    return out
  }, [tree])

  const currentId = useMemo(() => {
    if (!flatPages.length) return null
    if (pageId && flatPages.includes(pageId)) return pageId
    return flatPages[0]
  }, [pageId, flatPages])

  const currentPage =
    manifest && currentLocale && currentId ? manifest.pages[`${currentLocale}/${currentId}`] : null

  const renderedBlocks = useMemo(() => {
    if (!currentPage) return []
    const all = splitBlocks(currentPage.content)
    // 首块为 # H1 时避免与页面顶部 <h1 className="ies-help__title"> 重复渲染双重 H1
    return all.length > 0 && all[0].type === 'h1' ? all.slice(1) : all
  }, [currentPage])

  const tocItems = useMemo(
    () =>
      renderedBlocks
        .map((block, index) => ({ block, index }))
        .filter(({ block }) => block.type === 'h2' || block.type === 'h3')
        .map(({ block, index }) => ({
          id: headingAnchorId(index),
          level: block.type === 'h3' ? 3 : 2,
          text: block.raw.replace(/`([^`]+)`/g, '$1').replace(/\*\*([^*]+)\*\*/g, '$1'),
        })),
    [renderedBlocks],
  )

  useEffect(() => {
    setActiveTocId(tocItems[0]?.id ?? null)
  }, [tocItems])

  // 章节定位(当前目录树中位置)
  const position = useMemo(() => {
    const idx = flatPages.indexOf(currentId || '')
    return { prev: idx > 0 ? flatPages[idx - 1] : null, next: idx >= 0 && idx < flatPages.length - 1 ? flatPages[idx + 1] : null }
  }, [flatPages, currentId])

  const searchResults = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q || !manifest || !currentLocale) return []
    const hits: Array<{ id: string; title: string; snippet: string }> = []
    for (const id of flatPages) {
      const page = manifest.pages[`${currentLocale}/${id}`]
      if (!page) continue
      const titleLower = page.title.toLowerCase()
      const contentLower = page.content.toLowerCase()
      const titleMatch = titleLower.includes(q)
      const contentIdx = contentLower.indexOf(q)
      if (!titleMatch && contentIdx === -1) continue
      let snippet = ''
      if (contentIdx !== -1) {
        const start = Math.max(0, contentIdx - 28)
        const end = Math.min(page.content.length, contentIdx + q.length + 52)
        snippet = page.content.slice(start, end).replace(/\s+/g, ' ').trim()
      }
      hits.push({ id, title: page.title, snippet })
      if (hits.length >= 30) break
    }
    return hits
  }, [searchQuery, manifest, currentLocale, flatPages])

  // 移动端目录打开时点击章节关闭
  const closeNav = useCallback(() => setNavOpen(false), [])

  if (!manifest) {
    return (
      <div className="ies-help">
        <main className="ies-help__main">
          <div className="ies-page-placeholder" role="status">
            <Icon name="info" size={24} />
            <p>{t('ies.common.loading')}</p>
          </div>
        </main>
      </div>
    )
  }

  const navTitle = pt('ies.help.nav_title')

  return (
    <div className="ies-help">

      <div className="ies-help__body">
        {/* 移动端目录开关 */}
        <button
          type="button"
          className="ies-help__nav-toggle"
          aria-expanded={navOpen}
          aria-controls="help-nav"
          onClick={() => setNavOpen((v) => !v)}
        >
          <Icon name="question" size={14} />
          <span>{navTitle}</span>
        </button>

        <nav
          id="help-nav"
          className={`ies-help__nav${navOpen ? ' ies-help__nav--open' : ''}`}
          aria-label={navTitle}
        >
          <div style={{ padding: '0 0 var(--ies-space-3) 0' }}>
            <input
              type="search"
              className="ies-input"
              style={{ width: '100%' }}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={locale === 'en' ? 'Search help topics...' : '搜索帮助文档…'}
              aria-label={locale === 'en' ? 'Search help documentation' : '搜索帮助文档'}
              data-testid="help-search-input"
            />
          </div>
          {searchQuery.trim() ? (
            <div data-testid="help-search-results">
              {searchResults.length > 0 ? (
                <ul className="ies-help__nav-list ies-help__nav-list--root">
                  {searchResults.map((hit) => (
                    <li key={hit.id} className="ies-help__nav-item">
                      <Link
                        to={`/help/${currentLocale}/${hit.id}`}
                        className="ies-help__nav-link"
                        aria-current={hit.id === currentId ? 'page' : undefined}
                        onClick={closeNav}
                      >
                        <div>{hit.title}</div>
                        {hit.snippet ? (
                          <div className="ies-text-note" style={{ fontSize: '0.75rem', opacity: 0.8 }}>
                            {hit.snippet}
                          </div>
                        ) : null}
                      </Link>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="ies-text-note" style={{ padding: 'var(--ies-space-2) 0' }}>
                  {locale === 'en' ? 'No matching chapters found.' : '未找到匹配的帮助章节。'}
                </p>
              )}
            </div>
          ) : (
            tree?.map((node, i) => (
              <ul key={i} className="ies-help__nav-list ies-help__nav-list--root">
                <TreeNode node={node} locale={currentLocale!} current={currentId || ''} onNavigate={closeNav} />
              </ul>
            ))
          )}
          {!tree && (
            <p className="ies-help__missing">
              {interpolate(pt('ies.help.locale_missing'), { locales: manifest.locales.join(', ') })}
            </p>
          )}
          <div className="ies-help__skill-box">
            <strong className="ies-help__skill-title">{pt('ies.help.skill_title')}</strong>
            <p className="ies-help__skill-desc">{pt('ies.help.skill_desc')}</p>
            <a
              href="/skills/pies-mcp-workflow.zip"
              download="pies-mcp-workflow.zip"
              className="ies-btn ies-btn--secondary ies-btn--sm"
              data-testid="help-skill-download"
            >
              {pt('ies.help.skill_download')}
            </a>
          </div>
        </nav>

        <main className="ies-help__content">
          {currentPage ? (
            <div className="ies-help__main-grid">
              <article className="ies-help__article">
                <h1 className="ies-help__title">{currentPage.title}</h1>
                <MarkdownContent blocks={renderedBlocks} locale={currentLocale!} />
                <nav className="ies-help__pager" aria-label={pt('ies.help.pager')}>
                  {position.prev && (
                    <Link to={`/help/${currentLocale}/${position.prev}`} className="ies-btn ies-btn--ghost ies-btn--sm">
                      ← {pt('ies.help.prev')}
                    </Link>
                  )}
                  <span className="ies-help__meta">
                    {interpolate(pt('ies.help.updated'), {
                      date: new Date(currentPage.updatedAt).toLocaleDateString(locale === 'en' ? 'en-US' : 'zh-CN'),
                    })}
                  </span>
                  {position.next && (
                    <Link to={`/help/${currentLocale}/${position.next}`} className="ies-btn ies-btn--ghost ies-btn--sm">
                      {pt('ies.help.next')} →
                    </Link>
                  )}
                </nav>
              </article>
              {tocItems.length >= 2 ? (
                <aside className="ies-help__toc" aria-label={locale === 'en' ? 'On this page' : '本页目录'}>
                  <h2 className="ies-help__toc-title">{locale === 'en' ? 'On this page' : '本页目录'}</h2>
                  <ul className="ies-help__toc-list">
                    {tocItems.map((item) => (
                      <li key={item.id}>
                        <a
                          href={`#${item.id}`}
                          className={`ies-help__toc-link ${item.level === 3 ? 'ies-help__toc-link--h3' : 'ies-help__toc-link--h2'}${activeTocId === item.id ? ' is-active' : ''}`}
                          onClick={() => setActiveTocId(item.id)}
                        >
                          {item.text}
                        </a>
                      </li>
                    ))}
                  </ul>
                </aside>
              ) : null}
            </div>
          ) : (
            <div className="ies-page-placeholder">
              <h1 className="ies-page-title">{pt('ies.help.not_found')}</h1>
              <p className="ies-page-subtitle">
                {interpolate(pt('ies.help.locale_missing'), { locales: manifest.locales.join(', ') })}
              </p>
            </div>
          )}
        </main>
      </div>
    </div>
  )
}
