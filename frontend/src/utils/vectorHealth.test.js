/**
 * `vectorHealth.js` 的纯逻辑测试（`node --test`，零依赖）。
 * 重点只有一件事：**"读不到"绝不能显示成 0**，以及
 * `not_visible`（数据在但检索读不到）必须和 `missing`（真的缺数据）区分开 ——
 * 这两件事的处置方式相反，混在一起就会让人去重灌没丢的数据。
 */
import test from 'node:test'
import assert from 'node:assert/strict'

import { isVectorDown, keywordPathView, metricOrDash, visibilityView } from './vectorHealth.js'

test('metricOrDash：null/undefined 是"读不到"，显示成 — 而不是 0', () => {
  assert.equal(metricOrDash(null), '—')
  assert.equal(metricOrDash(undefined), '—')
  assert.equal(metricOrDash(0), '0') // 真的有 0 条与"没有数字"是两回事
  assert.equal(metricOrDash(27), '27')
})

test('visibilityView：not_visible 与 missing 必须是不同颜色、不同说法', () => {
  const nv = visibilityView('not_visible')
  const miss = visibilityView('missing')
  assert.equal(nv.type, 'danger')
  assert.equal(miss.type, 'warning')
  assert.notEqual(nv.label, miss.label)
  assert.match(nv.label, /未加载|未落盘/) // 要说清楚是"读不到"，不是"没有"
})

test('visibilityView：六种结论都有映射，不会漏成空白标签', () => {
  for (const key of ['ok', 'empty', 'missing', 'not_visible', 'partial', 'unknown']) {
    const v = visibilityView(key)
    assert.ok(v.label, `${key} 没有文案`)
    assert.ok(['success', 'info', 'warning', 'danger'].includes(v.type), `${key} 颜色非法`)
  }
})

test('visibilityView：后端加了新枚举值时降级显示原值，而不是渲染崩掉', () => {
  assert.deepEqual(visibilityView('brand_new_state'), { type: 'info', label: 'brand_new_state' })
  assert.equal(visibilityView(null).label, '未自检')
})

test('isVectorDown：只有 available===false 才算不可用，未自检不算', () => {
  assert.equal(isVectorDown({ available: false }), true)
  assert.equal(isVectorDown({ available: true }), false)
  assert.equal(isVectorDown(null), false)
})

// ---- 关键词路（MySQL FULLTEXT）----
// 与向量路分开是因为**处置相反**：向量读不到要去 Milvus 侧 load+flush，
// 关键词路挂了要 OPTIMIZE TABLE document_chunks，两者都不是"重新向量化"。
// 界面要是把 not_usable 显示成一句含糊的"自检未通过"，管理员就会去点重灌。

test('keywordPathView：not_usable 是 danger，且文案必须指向重建索引', () => {
  const v = keywordPathView('not_usable')
  assert.equal(v.type, 'danger')
  assert.match(v.label, /索引/)
  assert.match(v.label, /OPTIMIZE TABLE document_chunks|重建/)
})

test('keywordPathView：not_usable 与 unknown/empty 不能撞色撞文案', () => {
  const down = keywordPathView('not_usable')
  for (const key of ['ok', 'empty', 'unknown']) {
    const other = keywordPathView(key)
    assert.notEqual(other.type, down.type, `${key} 与 not_usable 同色，故障会被看漏`)
    assert.notEqual(other.label, down.label)
  }
})

test('keywordPathView：四种结论都有映射，未知值降级不崩', () => {
  for (const key of ['ok', 'not_usable', 'empty', 'unknown']) {
    const v = keywordPathView(key)
    assert.ok(v.label, `${key} 没有文案`)
    assert.ok(['success', 'info', 'warning', 'danger'].includes(v.type), `${key} 颜色非法`)
  }
  assert.deepEqual(keywordPathView('brand_new_state'), { type: 'info', label: 'brand_new_state' })
  assert.equal(keywordPathView(null).label, '未自检')
})

test('keywordPathView：probe_failed 不许和 unknown 共用说法', () => {
  // 2026-10-27 在演示栈上真删了一次 FULLTEXT 索引才暴露这条：
  // 两者混成一个值时，界面写的是「本环境没有第二条召回路」，
  // 读的人以为是自己环境不支持，而事实是线上关键词路已经挂了。
  const failed = keywordPathView('probe_failed')
  const na = keywordPathView('unknown')
  assert.notEqual(failed.label, na.label)
  assert.notEqual(failed.type, na.type)
  assert.equal(failed.type, 'warning')
  assert.match(failed.label, /探测失败|没测成/)
})
