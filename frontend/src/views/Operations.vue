<script setup>
/**
 * 质量运营与全公司运营看板（仅系统管理员，V2.2）。
 *
 * 两个核心标签页构成企业级数据飞轮：
 *   1. 全公司运营与成本看板：来自无正文 `qa_telemetry` 表，聚合全员提问趋势、活跃人数、
 *      FAQ 拦截占比、无命中率、按模式/模型 Token 与估算费用、P50/P95 延迟与平均 TTFT；
 *   2. Bad Case 差评运营台：集中筛选「没用」反馈，展开查看原提问/AI 答案/当时引用，
 *      支持「一键转 FAQ」「标记处置状态」「一键导出评测用例 JSON」。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { adminOpsApi, knowledgeApi } from '../api'

const activeTab = ref('analytics')

// ==================== 1. 全公司运营与成本看板 ====================
const days = ref(7)
const analyticsLoading = ref(false)
const analytics = ref(null)

async function loadAnalytics() {
  analyticsLoading.value = true
  try {
    const body = await adminOpsApi.analyticsOverview(days.value)
    analytics.value = body.data || null
  } catch {
    /* 拦截器已提示 */
  } finally {
    analyticsLoading.value = false
  }
}

function pctText(ratio) {
  return `${((Number(ratio) || 0) * 100).toFixed(1)}%`
}

function usdText(v) {
  return `$${(Number(v) || 0).toFixed(4)}`
}

const maxDailyTotal = computed(() => {
  const list = analytics.value?.daily_trend || []
  return Math.max(1, ...list.map((d) => d.total || 0))
})

const MODE_LABELS = {
  rag: '纯 RAG',
  agent: 'Agent 多步',
  faq: 'FAQ 拦截',
  catalog: '文档目录',
}

// ==================== 2. Bad Case 差评运营台 ====================
const kbOptions = ref([])
const fbLoading = ref(false)
const fbItems = ref([])
const fbTotal = ref(0)
const fbFilter = reactive({
  rating: 'down',
  status: '',
  reason: '',
  kb_id: null,
})

const STATUS_OPTIONS = [
  { value: 'open', label: '待处理', type: 'danger' },
  { value: 'resolved_faq', label: '已转 FAQ', type: 'success' },
  { value: 'resolved_doc', label: '待补文档', type: 'warning' },
  { value: 'exported_eval', label: '已导出评测', type: 'primary' },
  { value: 'ignored', label: '已忽略', type: 'info' },
]

const REASON_OPTIONS = ['答案错误', '与问题无关', '文不对题', '信息过时', '其他']

function statusMeta(code) {
  return STATUS_OPTIONS.find((s) => s.value === code) || { label: code, type: 'info' }
}

async function loadKbs() {
  try {
    const body = await knowledgeApi.list()
    kbOptions.value = body.data || []
  } catch {
    kbOptions.value = []
  }
}

async function loadFeedbacks() {
  fbLoading.value = true
  try {
    const params = { limit: 100, offset: 0 }
    if (fbFilter.rating) params.rating = fbFilter.rating
    if (fbFilter.status) params.status = fbFilter.status
    if (fbFilter.reason) params.reason = fbFilter.reason
    if (fbFilter.kb_id) params.kb_id = fbFilter.kb_id
    const body = await adminOpsApi.feedbacks(params)
    fbItems.value = body.data?.items || []
    fbTotal.value = body.data?.total || 0
  } catch {
    /* 拦截器已提示 */
  } finally {
    fbLoading.value = false
  }
}

// ---- 标记处置状态弹窗 ----
const statusDialogVisible = ref(false)
const statusSaving = ref(false)
const statusTarget = ref(null)
const statusForm = reactive({ status: 'open', resolution_note: '' })

function openStatusDialog(row) {
  statusTarget.value = row
  statusForm.status = row.status || 'open'
  statusForm.resolution_note = row.resolution_note || ''
  statusDialogVisible.value = true
}

async function saveStatus() {
  if (!statusTarget.value) return
  statusSaving.value = true
  try {
    await adminOpsApi.updateFeedback(statusTarget.value.id, {
      status: statusForm.status,
      resolution_note: statusForm.resolution_note.trim() || null,
    })
    ElMessage.success('处置状态已更新')
    statusDialogVisible.value = false
    await Promise.all([loadFeedbacks(), loadAnalytics()])
  } catch {
    /* 拦截器已提示 */
  } finally {
    statusSaving.value = false
  }
}

// ---- 一键转 FAQ 弹窗 ----
const faqDialogVisible = ref(false)
const faqSaving = ref(false)
const faqTarget = ref(null)
const faqForm = reactive({
  knowledge_base_id: null,
  question: '',
  answer: '',
  aliasesText: '',
  resolution_note: '',
})

function openToFaqDialog(row) {
  faqTarget.value = row
  faqForm.knowledge_base_id = row.kb_ids?.[0] || kbOptions.value[0]?.id || null
  faqForm.question = row.question || ''
  faqForm.answer = ''
  faqForm.aliasesText = ''
  faqForm.resolution_note = ''
  faqDialogVisible.value = true
}

async function submitToFaq() {
  if (!faqTarget.value) return
  if (!faqForm.knowledge_base_id || !faqForm.question.trim() || !faqForm.answer.trim()) {
    ElMessage.warning('请填写知识库、标准问题与标准答案')
    return
  }
  const aliases = faqForm.aliasesText
    .split(/[\n,，;；]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  faqSaving.value = true
  try {
    await adminOpsApi.feedbackToFaq(faqTarget.value.id, {
      knowledge_base_id: faqForm.knowledge_base_id,
      question: faqForm.question.trim(),
      answer: faqForm.answer.trim(),
      aliases: aliases.length ? aliases : null,
      resolution_note: faqForm.resolution_note.trim() || null,
    })
    ElMessage.success('已成功转为知识库 FAQ 并更新状态')
    faqDialogVisible.value = false
    await Promise.all([loadFeedbacks(), loadAnalytics()])
  } catch {
    /* 拦截器已提示 */
  } finally {
    faqSaving.value = false
  }
}

// ---- 一键导出评测用例 JSON ----
const exporting = ref(false)
async function exportEvalCases() {
  exporting.value = true
  try {
    const params = { mark_exported: true }
    if (fbFilter.status) params.status = fbFilter.status
    if (fbFilter.reason) params.reason = fbFilter.reason
    const body = await adminOpsApi.exportEval(params)
    const payload = body.data || { count: 0, cases: [] }
    if (!payload.count) {
      ElMessage.info('当前筛选条件下暂无可导出的差评用例')
      return
    }
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: 'application/json;charset=utf-8',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `badcase_eval_${new Date().toISOString().slice(0, 10)}.json`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    ElMessage.success(`已导出 ${payload.count} 条评测用例 JSON`)
    await Promise.all([loadFeedbacks(), loadAnalytics()])
  } catch {
    /* 拦截器已提示 */
  } finally {
    exporting.value = false
  }
}

onMounted(async () => {
  await Promise.all([loadAnalytics(), loadKbs(), loadFeedbacks()])
})
</script>

<template>
  <div>
    <el-tabs v-model="activeTab" type="border-card">
      <!-- ==================== Tab 1: 全公司运营与成本看板 ==================== -->
      <el-tab-pane label="全公司运营与成本看板" name="analytics">
        <div class="toolbar">
          <div class="toolbar-left">
            <span class="toolbar-title">统计周期：</span>
            <el-radio-group v-model="days" size="small" @change="loadAnalytics">
              <el-radio-button :value="7">近 7 天</el-radio-button>
              <el-radio-button :value="14">近 14 天</el-radio-button>
              <el-radio-button :value="30">近 30 天</el-radio-button>
              <el-radio-button :value="90">近 90 天</el-radio-button>
            </el-radio-group>
          </div>
          <el-button size="small" :loading="analyticsLoading" @click="loadAnalytics">刷新</el-button>
        </div>

        <div v-loading="analyticsLoading">
          <template v-if="analytics">
            <div class="kpi-grid">
              <div class="kpi-card">
                <div class="kpi-label">总提问量 / 活跃人数</div>
                <div class="kpi-value">{{ analytics.total_queries }} <span class="kpi-sub">/ {{ analytics.active_users }} 人</span></div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">有依据命中率</div>
                <div class="kpi-value good">{{ pctText(analytics.hit_rate) }}</div>
                <div class="kpi-foot">无命中 / 拒答率 {{ pctText(analytics.no_evidence_rate) }}</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">FAQ 拦截省钱占比</div>
                <div class="kpi-value primary">{{ pctText(analytics.faq_hit_rate) }}</div>
                <div class="kpi-foot">不调大模型、零 Token 消耗</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">Token 总消耗 &amp; 估算费用</div>
                <div class="kpi-value">{{ (analytics.total_tokens || 0).toLocaleString() }}</div>
                <div class="kpi-foot">估算 {{ usdText(analytics.total_cost_usd) }}（入 {{ analytics.total_input_tokens }} / 出 {{ analytics.total_output_tokens }}）</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">响应延迟 P50 / P95</div>
                <div class="kpi-value">{{ analytics.p50_elapsed_ms }} <span class="kpi-sub">/ {{ analytics.p95_elapsed_ms }} ms</span></div>
                <div class="kpi-foot">平均首字 TTFT：{{ analytics.avg_ttft_ms != null ? `${analytics.avg_ttft_ms} ms` : '暂无流式数据' }}</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">待处理差评（Bad Case）</div>
                <div class="kpi-value" :class="{ warn: analytics.feedback_summary?.open_down > 0 }">
                  {{ analytics.feedback_summary?.open_down ?? 0 }}
                </div>
                <div class="kpi-foot">
                  累计 {{ analytics.feedback_summary?.total_down ?? 0 }} 条 · 已转 FAQ {{ analytics.feedback_summary?.resolved_faq ?? 0 }}
                </div>
              </div>
            </div>

            <div class="section-grid">
              <el-card shadow="never" class="sub-card">
                <template #header><span>每日提问与 Token 趋势</span></template>
                <div class="trend-list">
                  <div v-for="pt in analytics.daily_trend" :key="pt.date" class="trend-row">
                    <span class="trend-date">{{ pt.date.slice(5) }}</span>
                    <div class="trend-bar-wrap">
                      <div
                        class="trend-bar"
                        :style="{ width: `${Math.max(pt.total ? 4 : 0, (pt.total / maxDailyTotal) * 100)}%` }"
                      />
                    </div>
                    <span class="trend-num">{{ pt.total }} 次</span>
                    <span class="trend-meta">FAQ {{ pt.faq_hits }} · 拒答 {{ pt.no_evidence }} · {{ pt.total_tokens }} tok</span>
                  </div>
                </div>
              </el-card>

              <el-card shadow="never" class="sub-card">
                <template #header><span>按问答模式分布</span></template>
                <el-table :data="analytics.by_mode" size="small" stripe>
                  <el-table-column label="模式" min-width="100">
                    <template #default="{ row }">{{ MODE_LABELS[row.mode] || row.mode }}</template>
                  </el-table-column>
                  <el-table-column prop="count" label="次数" width="70" align="right" />
                  <el-table-column label="命中率" width="80" align="right">
                    <template #default="{ row }">{{ pctText(row.hit_rate) }}</template>
                  </el-table-column>
                  <el-table-column prop="total_tokens" label="Tokens" width="90" align="right" />
                  <el-table-column label="估算费用" width="90" align="right">
                    <template #default="{ row }">{{ usdText(row.cost_usd) }}</template>
                  </el-table-column>
                </el-table>

                <div class="sub-head">按模型 Token 与成本分布</div>
                <el-table :data="analytics.by_model" size="small" stripe>
                  <el-table-column prop="model" label="模型" min-width="140" show-overflow-tooltip />
                  <el-table-column prop="count" label="次数" width="65" align="right" />
                  <el-table-column prop="total_tokens" label="Tokens" width="90" align="right" />
                  <el-table-column label="估算费用" width="90" align="right">
                    <template #default="{ row }">{{ usdText(row.cost_usd) }}</template>
                  </el-table-column>
                </el-table>
              </el-card>
            </div>
          </template>
        </div>
      </el-tab-pane>

      <!-- ==================== Tab 2: Bad Case 差评运营工作台 ==================== -->
      <el-tab-pane name="badcase">
        <template #label>
          <span>Bad Case 运营工作台</span>
          <el-badge
            v-if="analytics?.feedback_summary?.open_down"
            :value="analytics.feedback_summary.open_down"
            type="danger"
            class="tab-badge"
          />
        </template>

        <div class="toolbar">
          <div class="toolbar-left">
            <el-select v-model="fbFilter.rating" style="width: 110px" @change="loadFeedbacks">
              <el-option label="仅差评" value="down" />
              <el-option label="仅好评" value="up" />
              <el-option label="全部评价" value="" />
            </el-select>
            <el-select v-model="fbFilter.status" placeholder="处置状态" clearable style="width: 130px" @change="loadFeedbacks">
              <el-option v-for="s in STATUS_OPTIONS" :key="s.value" :label="s.label" :value="s.value" />
            </el-select>
            <el-select v-model="fbFilter.reason" placeholder="差评原因" clearable style="width: 130px" @change="loadFeedbacks">
              <el-option v-for="r in REASON_OPTIONS" :key="r" :label="r" :value="r" />
            </el-select>
            <el-select v-model="fbFilter.kb_id" placeholder="关联知识库" clearable style="width: 160px" @change="loadFeedbacks">
              <el-option v-for="kb in kbOptions" :key="kb.id" :label="kb.name" :value="kb.id" />
            </el-select>
            <el-button :loading="fbLoading" @click="loadFeedbacks">刷新</el-button>
          </div>
          <el-button type="primary" plain :loading="exporting" @click="exportEvalCases">
            导出评测用例 JSON
          </el-button>
        </div>

        <el-table v-loading="fbLoading" :data="fbItems" stripe row-key="id">
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="expand-box">
                <div class="expand-block">
                  <div class="expand-title">原提问</div>
                  <div class="expand-text">{{ row.question || '（无前置提问）' }}</div>
                </div>
                <div class="expand-block">
                  <div class="expand-title">AI 回答（mode={{ row.answer_mode || '-' }}）</div>
                  <div class="expand-text pre">{{ row.answer }}</div>
                </div>
                <div v-if="row.comment" class="expand-block">
                  <div class="expand-title">员工差评备注</div>
                  <div class="expand-text">{{ row.comment }}</div>
                </div>
                <div v-if="row.sources?.length" class="expand-block">
                  <div class="expand-title">当时引用来源（{{ row.sources.length }} 条）</div>
                  <div v-for="(s, idx) in row.sources" :key="idx" class="src-line">
                    <el-tag size="small" type="info">[{{ s.index || idx + 1 }}]</el-tag>
                    <b>{{ s.document_name }}</b>
                    <span v-if="s.page_number">第 {{ s.page_number }} 页</span>
                    <span v-if="s.section_path" class="muted"> · {{ s.section_path }}</span>
                    <div class="muted">{{ s.snippet }}</div>
                  </div>
                </div>
                <div v-if="row.resolution_note" class="expand-block">
                  <div class="expand-title">运营处理备注</div>
                  <div class="expand-text">{{ row.resolution_note }}</div>
                </div>
              </div>
            </template>
          </el-table-column>

          <el-table-column prop="id" label="ID" width="64" />
          <el-table-column label="原提问" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.question || '—' }}</template>
          </el-table-column>
          <el-table-column label="原因" width="110">
            <template #default="{ row }">
              <el-tag v-if="row.reason" size="small" type="danger" effect="plain">{{ row.reason }}</el-tag>
              <span v-else class="muted">—</span>
            </template>
          </el-table-column>
          <el-table-column prop="username" label="反馈人" width="110" />
          <el-table-column label="处置状态" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="statusMeta(row.status).type">
                {{ statusMeta(row.status).label }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="时间" width="145">
            <template #default="{ row }">
              {{ (row.updated_at || '').replace('T', ' ').slice(0, 16) }}
            </template>
          </el-table-column>
          <el-table-column label="操作" width="175" fixed="right">
            <template #default="{ row }">
              <el-button link type="success" @click="openToFaqDialog(row)">转 FAQ</el-button>
              <el-button link type="primary" @click="openStatusDialog(row)">标记状态</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="table-foot">共 {{ fbTotal }} 条记录（点击行左侧箭头展开完整问答与引用）</div>
      </el-tab-pane>
    </el-tabs>

    <!-- 标记处置状态弹窗 -->
    <el-dialog v-model="statusDialogVisible" title="更新 Bad Case 处置状态" width="460px">
      <el-form label-width="80px">
        <el-form-item label="处置状态">
          <el-select v-model="statusForm.status" style="width: 100%">
            <el-option v-for="s in STATUS_OPTIONS" :key="s.value" :label="s.label" :value="s.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="处理备注">
          <el-input
            v-model="statusForm.resolution_note"
            type="textarea"
            :rows="3"
            maxlength="500"
            placeholder="例如：已通知 HR 补充 2026 版差旅报销文档"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="statusDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="statusSaving" @click="saveStatus">保存</el-button>
      </template>
    </el-dialog>

    <!-- 一键转 FAQ 弹窗 -->
    <el-dialog v-model="faqDialogVisible" title="一键转为知识库 FAQ" width="560px">
      <el-form label-width="90px">
        <el-form-item label="目标知识库">
          <el-select v-model="faqForm.knowledge_base_id" style="width: 100%" placeholder="选择写入的知识库">
            <el-option v-for="kb in kbOptions" :key="kb.id" :label="kb.name" :value="kb.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="标准问题">
          <el-input v-model="faqForm.question" maxlength="200" />
        </el-form-item>
        <el-form-item label="同义问法">
          <el-input
            v-model="faqForm.aliasesText"
            type="textarea"
            :rows="2"
            placeholder="可选，多个同义问法用逗号或换行分隔，均参与归一化精准命中"
          />
        </el-form-item>
        <el-form-item label="标准答案">
          <el-input
            v-model="faqForm.answer"
            type="textarea"
            :rows="4"
            maxlength="2000"
            placeholder="填写人工核定后的标准答案（命中即返回，不再调大模型）"
          />
        </el-form-item>
        <el-form-item label="关闭备注">
          <el-input v-model="faqForm.resolution_note" placeholder="可选" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="faqDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="faqSaving" @click="submitToFaq">确认转 FAQ</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}
.toolbar-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.toolbar-title {
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}
.kpi-card {
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 14px 16px;
}
.kpi-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-bottom: 6px;
}
.kpi-value {
  font-size: 22px;
  font-weight: 700;
  color: var(--el-text-color-primary);
}
.kpi-value.good {
  color: var(--el-color-success);
}
.kpi-value.primary {
  color: var(--el-color-primary);
}
.kpi-value.warn {
  color: var(--el-color-danger);
}
.kpi-sub {
  font-size: 13px;
  font-weight: 400;
  color: var(--el-text-color-secondary);
}
.kpi-foot {
  margin-top: 4px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.section-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}
@media (max-width: 1024px) {
  .section-grid {
    grid-template-columns: 1fr;
  }
}
.sub-card {
  border-radius: 8px;
}
.sub-head {
  margin: 14px 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}
.trend-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.trend-row {
  display: grid;
  grid-template-columns: 48px 1fr 56px 190px;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.trend-date {
  color: var(--el-text-color-secondary);
  font-variant-numeric: tabular-nums;
}
.trend-bar-wrap {
  height: 10px;
  background: var(--el-fill-color-light);
  border-radius: 5px;
  overflow: hidden;
}
.trend-bar {
  height: 100%;
  background: var(--el-color-primary);
  border-radius: 5px;
  transition: width 0.25s;
}
.trend-num {
  text-align: right;
  font-weight: 600;
}
.trend-meta {
  color: var(--el-text-color-secondary);
  font-size: 11px;
  text-align: right;
}
.tab-badge {
  margin-left: 6px;
}
.expand-box {
  padding: 10px 18px;
  background: var(--el-fill-color-lighter);
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.expand-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
  margin-bottom: 4px;
}
.expand-text {
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-primary);
}
.expand-text.pre {
  white-space: pre-wrap;
}
.src-line {
  font-size: 12px;
  padding: 6px 8px;
  background: var(--el-bg-color);
  border-radius: 4px;
  margin-bottom: 6px;
}
.muted {
  color: var(--el-text-color-secondary);
}
.table-foot {
  margin-top: 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
