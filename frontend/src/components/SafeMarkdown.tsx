/**
 * 安全 Markdown 渲染器（FE-DOC-01 / 宪法 §15.10：零 dangerouslySetInnerHTML）。
 *
 * 复用 helpMarkdown.ts 的 splitBlocks，支持：
 * - 标题、段落、无序/有序列表、表格、引用、围栏代码块、分隔线
 * - 行内代码、粗体、安全外部链接 (https?://)
 * - 仅允许通过白名单 resolveImageSrc 解析为 /api/ecosystem/... 或 https?:// 的图片 ![alt](src)
 */

import type { ReactNode } from 'react'
import { splitBlocks } from '../lib/helpMarkdown'
import type { Block } from '../lib/helpMarkdown'

export interface SafeMarkdownProps {
  content: string
  /** 将 Markdown 内相对或站内图片路径解析为安全渲染 URL；返回 null 时不渲染 <img>。 */
  resolveImageSrc?: (rawSrc: string) => string | null
  /** 点击已渲染图片时的放大预览回调。 */
  onImageClick?: (resolvedSrc: string, alt: string) => void
  className?: string
}

function defaultResolveImageSrc(rawSrc: string): string | null {
  const trimmed = rawSrc.trim()
  if (/^https?:\/\//i.test(trimmed)) return trimmed
  if (trimmed.startsWith('/api/ecosystem/')) return trimmed
  return null
}

function renderInline(
  text: string,
  key: number,
  resolveSrc: (raw: string) => string | null,
  onImageClick?: (src: string, alt: string) => void,
): ReactNode {
  const mCode = /`([^`]+)`/.exec(text)
  if (mCode) {
    return (
      <span key={key}>
        {renderInline(text.slice(0, mCode.index), key * 10 + 1, resolveSrc, onImageClick)}
        <code className="ies-help__code-inline">{mCode[1]}</code>
        {renderInline(text.slice(mCode.index + mCode[0].length), key * 10 + 2, resolveSrc, onImageClick)}
      </span>
    )
  }

  const mImg = /!\[([^\]]*)\]\(([^)\s]+)\)/.exec(text)
  if (mImg) {
    const alt = mImg[1] || ''
    const resolved = resolveSrc(mImg[2])
    return (
      <span key={key}>
        {renderInline(text.slice(0, mImg.index), key * 10 + 1, resolveSrc, onImageClick)}
        {resolved ? (
          onImageClick ? (
            <button
              type="button"
              className="ies-md-img-btn"
              onClick={() => onImageClick(resolved, alt)}
              title={alt || undefined}
            >
              <img src={resolved} alt={alt} className="ies-md-img" />
            </button>
          ) : (
            <img src={resolved} alt={alt} className="ies-md-img" />
          )
        ) : (
          <span className="ies-help__link-invalid">{alt || mImg[2]}</span>
        )}
        {renderInline(text.slice(mImg.index + mImg[0].length), key * 10 + 2, resolveSrc, onImageClick)}
      </span>
    )
  }

  const mLink = /\[([^\]]+)\]\(([^)\s]+)\)/.exec(text)
  if (mLink) {
    const rawHref = mLink[2].trim()
    const isSafe = /^https?:\/\//i.test(rawHref) || /^mailto:/i.test(rawHref)
    return (
      <span key={key}>
        {renderInline(text.slice(0, mLink.index), key * 10 + 1, resolveSrc, onImageClick)}
        {isSafe ? (
          <a
            href={rawHref}
            className="ies-help__link"
            rel={/^https?:/i.test(rawHref) ? 'noopener noreferrer' : undefined}
            target={/^https?:/i.test(rawHref) ? '_blank' : undefined}
          >
            {mLink[1]}
          </a>
        ) : (
          <span className="ies-help__link-invalid">{mLink[1]}</span>
        )}
        {renderInline(text.slice(mLink.index + mLink[0].length), key * 10 + 2, resolveSrc, onImageClick)}
      </span>
    )
  }

  const mStrong = /\*\*([^*]+)\*\*/.exec(text)
  if (mStrong) {
    return (
      <span key={key}>
        {renderInline(text.slice(0, mStrong.index), key * 10 + 1, resolveSrc, onImageClick)}
        <strong>{mStrong[1]}</strong>
        {renderInline(text.slice(mStrong.index + mStrong[0].length), key * 10 + 2, resolveSrc, onImageClick)}
      </span>
    )
  }

  return <span key={key}>{text}</span>
}

function renderBlock(
  block: Block,
  index: number,
  resolveSrc: (raw: string) => string | null,
  onImageClick?: (src: string, alt: string) => void,
): ReactNode {
  switch (block.type) {
    case 'h1':
    case 'h2':
      return (
        <h2 key={index} className="ies-help__h2">
          {renderInline(block.raw, 0, resolveSrc, onImageClick)}
        </h2>
      )
    case 'h3':
      return (
        <h3 key={index} className="ies-help__h3">
          {renderInline(block.raw, 0, resolveSrc, onImageClick)}
        </h3>
      )
    case 'h4':
      return (
        <h4 key={index} className="ies-help__h4">
          {renderInline(block.raw, 0, resolveSrc, onImageClick)}
        </h4>
      )
    case 'h5':
    case 'h6':
      return (
        <h5 key={index} className="ies-help__h5">
          {renderInline(block.raw, 0, resolveSrc, onImageClick)}
        </h5>
      )
    case 'p': {
      const standaloneImg = /^!\[([^\]]*)\]\(([^)\s]+)\)$/.exec(block.raw.trim())
      if (standaloneImg) {
        const alt = standaloneImg[1] || ''
        const resolved = resolveSrc(standaloneImg[2])
        if (resolved) {
          return (
            <figure key={index} className="ies-md-figure">
              {onImageClick ? (
                <button
                  type="button"
                  className="ies-md-img-btn"
                  onClick={() => onImageClick(resolved, alt)}
                >
                  <img src={resolved} alt={alt} className="ies-md-img" />
                </button>
              ) : (
                <img src={resolved} alt={alt} className="ies-md-img" />
              )}
              {alt ? <figcaption className="ies-md-caption">{alt}</figcaption> : null}
            </figure>
          )
        }
      }
      return (
        <p key={index} className="ies-help__p">
          {renderInline(block.raw, 0, resolveSrc, onImageClick)}
        </p>
      )
    }
    case 'ul':
      return (
        <ul key={index} className="ies-help__ul">
          {block.raw.split('\n').map((item, i) => (
            <li key={i}>{renderInline(item, i, resolveSrc, onImageClick)}</li>
          ))}
        </ul>
      )
    case 'ol':
      return (
        <ol key={index} className="ies-help__ol">
          {block.raw.split('\n').map((item, i) => (
            <li key={i}>{renderInline(item, i, resolveSrc, onImageClick)}</li>
          ))}
        </ol>
      )
    case 'blockquote':
      return (
        <blockquote key={index} className="ies-help__blockquote">
          {renderInline(block.raw, 0, resolveSrc, onImageClick)}
        </blockquote>
      )
    case 'table': {
      const rows = block.raw
        .split('\n')
        .filter((l) => l.trim() && !/^\s*\|?[\s:|-]+\|?\s*$/.test(l))
        .map((l) => l.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map((c) => c.trim()))
      if (rows.length < 2) return null
      const [head, ...body] = rows
      return (
        <div key={index} className="ies-help__table-wrap">
          <table className="ies-help__table">
            <thead>
              <tr>
                {head.map((h, i) => (
                  <th key={i} scope="col">
                    {renderInline(h, i, resolveSrc, onImageClick)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {body.map((row, i) => (
                <tr key={i}>
                  {row.map((cell, j) => (
                    <td key={j}>{renderInline(cell, j, resolveSrc, onImageClick)}</td>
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
      const lines = body.filter((l, idx) => idx < body.length - 1 || !/^\s*```\s*$/.test(l))
      return (
        <pre key={index} className="ies-help__code">
          <code>{lines.join('\n')}</code>
        </pre>
      )
    }
    case 'hr':
      return <hr key={index} className="ies-help__hr" />
  }
}

export function SafeMarkdown({
  content,
  resolveImageSrc,
  onImageClick,
  className,
}: SafeMarkdownProps) {
  const blocks = splitBlocks(content)
  const resolver = resolveImageSrc ?? defaultResolveImageSrc
  return (
    <div className={className ? `ies-help__markdown ${className}` : 'ies-help__markdown'}>
      {blocks.map((block, idx) => renderBlock(block, idx, resolver, onImageClick))}
    </div>
  )
}
