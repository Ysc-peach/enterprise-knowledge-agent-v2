/**
 * 安全的 Markdown 渲染与行内 `[n]` 引用标记转换。
 *
 * 安全红线：
 *  1. markdown-it 关闭 raw HTML（`html: false`），杜绝直接注入标签；
 *  2. 额外经过 DOMPurify 清洗，只放行安全属性与 `data-cite`；
 *  3. 仅把正文中的 `[n]`（且 n 在当前回答的 sources 范围内）替换成可点击的
 *     `<button class="inline-cite" data-cite="n" type="button">[n]</button>`，
 *     代码块 `<code>` / `<pre>` 内部不替换，避免误伤数组下标如 `arr[1]`。
 */
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
})

// 外部链接新窗口打开并补齐 rel 防 tabnabbing
const defaultLinkOpen =
  md.renderer.rules.link_open ||
  ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet('target', '_blank')
  tokens[idx].attrSet('rel', 'noopener noreferrer')
  return defaultLinkOpen(tokens, idx, options, env, self)
}

/**
 * 仅在 HTML 标签外且不在 `<code>` / `<pre>` 块内替换 `[n]` 为可点击引用按钮。
 *
 * @param {string} html 已渲染好的 HTML
 * @param {Set<number>} validIndices 本条回答真实存在的引用编号集合
 */
export function linkifyCitations(html, validIndices) {
  if (!html || !validIndices || validIndices.size === 0) return html

  // 按 HTML 标签切分，只处理纯文本段，同时追踪是否处于 code/pre 内部
  const parts = html.split(/(<[^>]+>)/g)
  let inCode = 0
  let inPre = 0

  return parts
    .map((part) => {
      if (part.startsWith('<') && part.endsWith('>')) {
        const lower = part.toLowerCase()
        if (lower.startsWith('<code')) inCode += 1
        else if (lower.startsWith('</code')) inCode = Math.max(0, inCode - 1)
        else if (lower.startsWith('<pre')) inPre += 1
        else if (lower.startsWith('</pre')) inPre = Math.max(0, inPre - 1)
        return part
      }
      if (inCode > 0 || inPre > 0) return part
      return part.replace(/\[(\d{1,3})\]/g, (match, numStr) => {
        const n = Number(numStr)
        if (!validIndices.has(n)) return match
        return `<button class="inline-cite" data-cite="${n}" type="button" title="点击查看引用 [${n}] 原文">[${n}]</button>`
      })
    })
    .join('')
}

/**
 * 将回答正文渲染为安全 HTML。
 *
 * @param {string} text 原始 Markdown 文本
 * @param {Array<{index: number}>} [sources] 当前回答的引用来源列表
 * @returns {string}
 */
export function renderAnswerMarkdown(text, sources = []) {
  if (!text) return ''
  const rawHtml = md.render(String(text))
  const validIndices = new Set(
    (sources || []).map((s) => Number(s?.index)).filter((n) => Number.isFinite(n) && n > 0)
  )
  const withCites = linkifyCitations(rawHtml, validIndices)

  // Node 单测环境无 window.document 时 DOMPurify.sanitize 不可用（已在 markdown-it 关掉 html:false）；
  // 浏览器运行时一律过 DOMPurify 二次清洗。
  if (typeof window !== 'undefined' && typeof DOMPurify?.sanitize === 'function') {
    return DOMPurify.sanitize(withCites, {
      ADD_ATTR: ['target', 'rel', 'data-cite', 'type', 'title'],
    })
  }
  return withCites
}
