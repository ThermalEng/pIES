/** 触发浏览器下载 Blob。 */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.style.display = 'none'
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}

/** 触发浏览器下载文本文件（默认 YAML UTF-8）。 */
export function downloadTextFile(
  filename: string,
  text: string,
  mimeType = 'text/yaml;charset=utf-8',
): void {
  downloadBlob(new Blob([text], { type: mimeType }), filename)
}
