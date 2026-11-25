import test from 'node:test'
import assert from 'node:assert/strict'

import { linkifyCitations, renderAnswerMarkdown } from './markdown.js'

test('renderAnswerMarkdown：渲染标题、加粗、列表与代码块，并转义原始 HTML', () => {
  const html = renderAnswerMarkdown('**年假**规则：\n\n- 满 1 年 5 天\n\n<script>alert(1)</script>')
  assert.ok(html.includes('<strong>年假</strong>'))
  assert.ok(html.includes('<li>满 1 年 5 天</li>'))
  assert.ok(!html.includes('<script>'), 'raw HTML 必须被转义')
  assert.ok(html.includes('&lt;script&gt;'))
})

test('linkifyCitations：仅把有效引用 [n] 转成按钮，不碰代码块与越界编号', () => {
  const sources = [{ index: 1 }, { index: 2 }]
  const html = renderAnswerMarkdown('依据制度 [1] 与 [2]，忽略 [9]，代码 `arr[1]` 不替换。', sources)
  assert.ok(html.includes('data-cite="1"'))
  assert.ok(html.includes('data-cite="2"'))
  assert.ok(!html.includes('data-cite="9"'), '不在 sources 里的 [9] 不应变成按钮')
  assert.ok(html.includes('<code>arr[1]</code>'), '代码块内的 [1] 不应被替换')
})

test('linkifyCitations：空 sources 时原样返回', () => {
  assert.equal(linkifyCitations('<p>hello [1]</p>', new Set()), '<p>hello [1]</p>')
})
