<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Promotion, Reading, VideoPause } from '@element-plus/icons-vue'

import { chatApi, chunkApi, conversationApi, faqApi, feedbackApi, knowledgeApi, streamChat } from '../api'
import ConversationList from '../components/ConversationList.vue'
import MemoryPanel from '../components/MemoryPanel.vue'
import FeedbackDialog from '../components/chat/FeedbackDialog.vue'
import MessageBubble from '../components/chat/MessageBubble.vue'
import SourceDrawer from '../components/chat/SourceDrawer.vue'
import { buildConversationMarkdown, formatStamp } from '../utils/exportMarkdown'
import { buildChatPayload, conversationTitle as conversationTitleOf, toChatMessage } from '../utils/chatView'

const route = useRoute()

const kbList = ref([])
const selectedKbs = ref([]) // 空 = 用当前用户全部可访问的库
const mode = ref('rag') // rag | agent
const query = ref('')
const asking = ref(false)
const messages = ref([])
const scroller = ref()

// ---- 会话 ----
const conversations = ref([])
const currentConvId = ref(null)
const convLoading = ref(false)
const convHasMore = ref(false)
const CONV_PAGE_SIZE = 50
const DETAIL_PAGE_SIZE = 50
const convHasOlder = ref(false)
let openSeq = 0
const olderLoading = ref(false)

const PHASE_TEXT = {
  start: '正在判定要不要查库…',
}

// ==================== dev-only：SSE 故障模拟 ====================
const MOCK_MODE = import.meta.env.DEV
  ? new URLSearchParams(location.search).get('mock')
  : null

function mockNonStreamUrl(agentMode) {
  return `/__mock__/${agentMode ? 'agent/' : ''}chat`
}

function streamUrl(agentMode) {
  if (!MOCK_MODE) {
    return agentMode ? '/api/agent/chat/stream' : '/api/chat/stream'
  }
  return `/__mock__/${agentMode ? 'agent/' : ''}chat/stream?mode=${MOCK_MODE}`
}

function setMock(m) {
  const q = new URLSearchParams(location.search)
  if (m) q.set('mock', m)
  else q.delete('mock')
  location.search = q.toString()
}

const MOCK_BUTTONS = [
  { mode: 'normal', label: '基准' },
  { mode: 'break', label: '吐 2 帧后断流' },
  { mode: 'http502', label: '反代 502' },
  { mode: 'error', label: '流内 error' },
  { mode: 'hang', label: '首帧前挂 3 秒' },
  { mode: 'unsaved', label: '落库失败' },
  { mode: 'truncated', label: '答案被截断' },
  { mode: 'withconv', label: '带会话 id' },
]

const canAsk = computed(() => !!query.value.trim() && !asking.value)
const isDev = import.meta.env.DEV
// 开发期默认隐藏故障模拟条，保持界面清爽；仅当 URL 带 ?debug=1 或 ?mock=... 时按需呼出
const showMockBar = computed(
  () =>
    isDev &&
    (!!MOCK_MODE ||
      new URLSearchParams(location.search).get('debug') === '1' ||
      route.query.debug === '1')
)

const emptyHint = computed(() => {
  const base =
    mode.value === 'agent'
      ? 'Agent 多步推理：自动拆解检索并评估资料充分性，适合跨文档对比与复杂制度问答。'
      : '纯 RAG 模式：极速混合检索 + 章节重排，答案严格依据公司文档并附可点击溯源引用。'
  return MOCK_MODE ? `⚠️ SSE 故障模拟中（${MOCK_MODE}）—— 这条请求不会打到后端。${base}` : base
})

const DEFAULT_PROMPTS = [
  { tag: '考勤休假', text: '年假可以休几天？' },
  { tag: '差旅报销', text: '杭州出差住宿上限是多少，餐补怎么算？' },
  { tag: '版本对比', text: 'CNC 车削 RevC 和 RevB 有哪些变化？' },
  { tag: '制度速查', text: '病假超过 1 天需要提交什么证明？' },
]

const welcomePrompts = computed(() => {
  if (faqs.value.length >= 2) {
    return faqs.value.slice(0, 4).map((f) => ({
      tag: '常见问题',
      text: f.question,
      faq: f,
    }))
  }
  return DEFAULT_PROMPTS
})

function pickWelcomePrompt(item) {
  if (item.faq) {
    askFaq(item.faq)
    return
  }
  query.value = item.text
  ask()
}

async function loadKbList() {
  try {
    const body = await knowledgeApi.list()
    kbList.value = body.data || []
  } catch {
    kbList.value = []
  }
}

async function loadConversations({ append = false } = {}) {
  if (convLoading.value) return
  convLoading.value = true
  try {
    const offset = append ? conversations.value.length : 0
    const body = await conversationApi.list({ limit: CONV_PAGE_SIZE, offset })
    const rows = body.data || []
    conversations.value = append ? [...conversations.value, ...rows] : rows
    convHasMore.value = rows.length === CONV_PAGE_SIZE
  } catch {
    if (!append) conversations.value = []
    convHasMore.value = false
  } finally {
    convLoading.value = false
  }
}

let streamAbort = null

function abortStream() {
  if (streamAbort) {
    streamAbort.abort()
    streamAbort = null
  }
}

function newConversation() {
  abortStream()
  currentConvId.value = null
  messages.value = []
  convHasOlder.value = false
}

async function openConversation(id) {
  if (id === currentConvId.value) return
  if (asking.value) {
    ElMessage.warning('正在回答中，等这次答完再切换会话')
    return
  }
  currentConvId.value = id
  const seq = ++openSeq
  try {
    const body = await conversationApi.detail(id, { limit: DETAIL_PAGE_SIZE })
    if (seq !== openSeq) return
    messages.value = (body.data?.messages || []).map(toChatMessage)
    convHasOlder.value = body.data?.has_more === true
    await scrollToBottom()
  } catch {
    if (seq !== openSeq) return
    messages.value = []
    convHasOlder.value = false
  }
}

async function loadOlderMessages() {
  if (olderLoading.value || !messages.value.length) return
  const oldest = messages.value.find((m) => m.id != null)
  if (!oldest) return

  olderLoading.value = true
  const box = scroller.value
  const heightBefore = box ? box.scrollHeight : 0
  try {
    const body = await conversationApi.detail(currentConvId.value, {
      limit: DETAIL_PAGE_SIZE,
      before_id: oldest.id,
    })
    const older = (body.data?.messages || []).map(toChatMessage)
    messages.value = [...older, ...messages.value]
    convHasOlder.value = body.data?.has_more === true
    await nextTick()
    if (box) box.scrollTop += box.scrollHeight - heightBefore
  } catch {
    /* 拦截器已提示 */
  } finally {
    olderLoading.value = false
  }
}

async function removeConversation(conv) {
  try {
    await ElMessageBox.confirm(`删除对话「${conv.title}」及其全部消息？`, '提示', { type: 'warning' })
  } catch {
    return
  }
  try {
    await conversationApi.remove(conv.id)
    ElMessage.success('已删除')
    if (currentConvId.value === conv.id) newConversation()
    await loadConversations()
  } catch {
    /* 拦截器已提示 */
  }
}

// ==================== 提问 ====================

const STREAM_FLUSH_MS = 50

async function ask() {
  if (!canAsk.value) return
  const text = query.value.trim()
  messages.value.push({ role: 'user', content: text })
  const payload = buildChatPayload(text, {
    selectedKbs: selectedKbs.value,
    conversationId: currentConvId.value,
  })
  query.value = ''
  asking.value = true
  await scrollToBottom()

  try {
    await askStream(payload, mode.value === 'agent')
  } finally {
    asking.value = false
    await scrollToBottom()
  }
}

async function askStream(payload, agentMode = false) {
  const slot = reactive({
    id: null,
    role: 'assistant',
    mode: agentMode ? 'agent' : 'rag',
    myFeedback: null,
    data: { answer: '', sources: [], hit: null, reranked: null, steps: [], answer_mode: null },
    streaming: true,
    phase: null,
  })
  messages.value.push(slot)

  const controller = new AbortController()
  streamAbort = controller

  let pending = ''
  let timer = null
  let lastScrollAt = 0

  const flush = () => {
    if (pending) {
      slot.data.answer += pending
      pending = ''
    }
  }
  const stopTimer = () => {
    if (timer) {
      clearInterval(timer)
      timer = null
    }
  }

  let ok = false
  let maybePersisted = false
  let gotEvent = false
  const mark = () => {
    gotEvent = true
  }

  try {
    await streamChat(
      payload,
      {
        status: (d) => {
          mark()
          slot.phase = d.phase
        },
        meta: (d) => {
          mark()
          Object.assign(slot.data, {
            sources: d.sources || [],
            hit: d.hit,
            answer_mode: d.answer_mode,
            reranked: d.reranked,
            searched_kb_ids: d.searched_kb_ids,
            skipped_orphans: d.skipped_orphans,
            model: d.model,
          })
        },
        delta: (d) => {
          mark()
          pending += d.text
          if (!timer) {
            timer = setInterval(() => {
              flush()
              const now = Date.now()
              if (now - lastScrollAt > 120) {
                lastScrollAt = now
                scrollToBottom()
              }
            }, STREAM_FLUSH_MS)
          }
        },
        step: (d) => {
          mark()
          slot.phase = null
          slot.data.steps.push(d)
          if (d.node === 'retrieve') slot.data.iterations = (slot.data.iterations || 0) + 1
        },
        done: (d) => {
          mark()
          slot.phase = null
          flush()
          slot.data.answer = d.answer
          if (d.message_id != null) slot.id = d.message_id
          if (d.usage) slot.data.usage = d.usage
          if (agentMode) {
            if (d.steps?.length) slot.data.steps = d.steps
            slot.data.iterations = d.iterations
            slot.data.elapsed_ms = d.elapsed_ms
          }
          slot.data.finish_reason = d.finish_reason
          if (d.answer_mode) slot.data.answer_mode = d.answer_mode
          if (d.saved === false) slot.unsaved = true
          if (d.conversation_id && !controller.signal.aborted) {
            currentConvId.value = d.conversation_id
          }
        },
      },
      {
        signal: controller.signal,
        url: streamUrl(agentMode),
      }
    )
    ok = true
  } catch (e) {
    flush()
    if (e?.name === 'AbortError') {
      slot.stopped = true
      maybePersisted = true
    } else if (gotEvent || e?.transport) {
      const recovered = await retryWithoutStream(slot, payload, agentMode, controller.signal)
      if (recovered) {
        maybePersisted = true
      } else if (slot.data.answer && e?.code === 'STREAM_TRUNCATED') {
        slot.cutoff = true
        maybePersisted = true
      } else if (slot.data.answer) {
        slot.interrupted = true
      } else {
        slot.error = true
        slot.content = slot.retryError
          ? `重新获取也失败了：${slot.retryError}`
          : e?.message || '请求失败，请稍后重试'
      }
    } else {
      slot.error = true
      slot.content = e?.message || '请求失败，请稍后重试'
    }
  } finally {
    stopTimer()
    flush()
    slot.streaming = false
    if (streamAbort === controller) streamAbort = null
  }
  if (ok || maybePersisted) await loadConversations()
}

async function retryWithoutStream(slot, payload, agentMode, signal) {
  slot.retrying = true
  try {
    const cfg = MOCK_MODE ? { signal, baseURL: '' } : { signal }
    const url = MOCK_MODE ? mockNonStreamUrl(agentMode) : undefined
    const body = agentMode
      ? await chatApi.askAgent(payload, cfg, url)
      : await chatApi.ask(payload, cfg, url)
    const d = body.data || {}
    if (d.message_id != null) slot.id = d.message_id
    Object.assign(slot.data, {
      answer: d.answer || '',
      sources: d.sources || [],
      hit: d.hit,
      reranked: d.reranked,
      answer_mode: d.answer_mode,
      iterations: d.iterations,
      searched_kb_ids: d.searched_kb_ids,
      skipped_orphans: d.skipped_orphans,
      model: d.model,
      usage: d.usage,
      finish_reason: d.finish_reason,
      elapsed_ms: d.elapsed_ms,
    })
    if (agentMode && d.steps?.length) slot.data.steps = d.steps
    if (d.conversation_id && !signal.aborted) {
      currentConvId.value = d.conversation_id
    }
    slot.recovered = true
    return true
  } catch (e2) {
    slot.retryError = e2?.message || '未知原因'
    return false
  } finally {
    slot.retrying = false
  }
}

async function scrollToBottom() {
  await nextTick()
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
}

function conversationTitle() {
  return conversationTitleOf(currentConvId.value, conversations.value)
}

// ==================== 答案反馈 ====================

const feedbackPending = ref(null)

async function sendFeedback(m, rating, reason = null, comment = null) {
  const before = m.myFeedback
  m.myFeedback = rating
  try {
    await feedbackApi.submit(m.id, { rating, reason, comment })
    ElMessage.success('感谢反馈')
  } catch {
    m.myFeedback = before
  }
}

function handleFeedbackDown(m) {
  if (m.myFeedback === 'down') {
    sendFeedback(m, 'up')
    return
  }
  feedbackPending.value = m
}

async function confirmDownFeedback({ reason, comment }) {
  const m = feedbackPending.value
  if (!m) return
  await sendFeedback(m, 'down', reason, comment)
  feedbackPending.value = null
}

// ==================== 引用溯源 ====================

const sourceDetail = ref(null)
const sourceLoading = ref(false)

async function openSource(s) {
  if (!s?.chunk_id) return
  sourceDetail.value = { loading: true, index: s.index, source: s }
  sourceLoading.value = true
  try {
    const body = await chunkApi.get(s.chunk_id)
    sourceDetail.value = { loading: false, index: s.index, source: s, data: body.data }
  } catch {
    sourceDetail.value = null
  } finally {
    sourceLoading.value = false
  }
}

async function navigateSourceChunk(chunkId) {
  if (!chunkId || !sourceDetail.value) return
  const { index, source } = sourceDetail.value
  sourceLoading.value = true
  try {
    const body = await chunkApi.get(chunkId)
    sourceDetail.value = { loading: false, index, source, data: body.data }
  } catch {
    /* 拦截器已提示 */
  } finally {
    sourceLoading.value = false
  }
}

// ==================== 常见问题（FAQ 置顶）====================

const faqs = ref([])
const singleKbId = computed(() =>
  selectedKbs.value.length === 1 ? selectedKbs.value[0] : null
)

async function loadFaqs() {
  if (singleKbId.value == null) {
    faqs.value = []
    return
  }
  try {
    const body = await faqApi.list(singleKbId.value)
    faqs.value = body.data || []
  } catch {
    faqs.value = []
  }
}

watch(singleKbId, loadFaqs)

async function askFaq(f) {
  query.value = f.question
  await ask()
}

function exportConversation() {
  if (!messages.value.length) return
  const md = buildConversationMarkdown({
    title: conversationTitle(),
    mode: mode.value,
    messages: messages.value,
    hasOlder: convHasOlder.value,
    stamp: formatStamp(new Date()),
  })
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.download = `${conversationTitle().replace(/[\\/:*?"<>|]/g, '_')}.md`
  a.href = url
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  ElMessage.success('已导出 Markdown')
}

async function applyRouteQuery() {
  const kbParam = Number(route.query.kb)
  if (kbParam && kbList.value.some((k) => k.id === kbParam)) {
    selectedKbs.value = [kbParam]
  }
  const convParam = Number(route.query.conv)
  if (convParam && convParam !== currentConvId.value) {
    await openConversation(convParam)
  }
}

onMounted(async () => {
  await Promise.all([loadKbList(), loadConversations()])
  await applyRouteQuery()
  await loadFaqs()
})

watch(
  () => [route.query.kb, route.query.conv],
  () => {
    applyRouteQuery()
  }
)

onBeforeUnmount(() => abortStream())
</script>

<template>
  <div class="chat-page">
    <aside class="side">
      <ConversationList
        :conversations="conversations"
        :current-id="currentConvId"
        :loading="convLoading"
        :has-more="convHasMore"
        @new="newConversation"
        @select="openConversation"
        @remove="removeConversation"
        @load-more="loadConversations({ append: true })"
      />
      <MemoryPanel />
    </aside>

    <div class="main-col">
      <div v-if="showMockBar" class="mock-bar">
        <span class="mock-bar-label">SSE 故障模拟</span>
        <button
          v-for="b in MOCK_BUTTONS"
          :key="b.mode"
          class="mock-btn"
          :class="{ on: MOCK_MODE === b.mode }"
          @click="setMock(b.mode)"
        >{{ b.label }}</button>
        <button v-if="MOCK_MODE" class="mock-btn off" @click="setMock(null)">关闭</button>
        <span class="mock-bar-hint">
          当前：<b>{{ MOCK_MODE || '未启用（连真后端）' }}</b>
          ｜流式与非流式都会走 mock，不花钱、不写库
          ｜rag / agent 切换决定模拟哪条协议
        </span>
      </div>

      <el-card class="head-card">
        <div class="head-row">
          <el-select
            v-model="selectedKbs"
            multiple
            collapse-tags
            collapse-tags-tooltip
            placeholder="检索范围：不选 = 我有权限的全部知识库"
            style="flex: 1; min-width: 240px"
          >
            <el-option v-for="kb in kbList" :key="kb.id" :label="kb.name" :value="kb.id" />
          </el-select>

          <el-radio-group v-model="mode">
            <el-radio-button value="rag">纯 RAG</el-radio-button>
            <el-radio-button value="agent">Agent 多步</el-radio-button>
          </el-radio-group>

          <el-button
            size="default"
            :disabled="!messages.length"
            title="把当前对话（含引用来源）导出为 Markdown"
            @click="exportConversation"
          >导出对话</el-button>
        </div>
        <div class="mode-hint">{{ emptyHint }}</div>
      </el-card>

      <el-card v-if="faqs.length" class="faq-card">
        <div class="faq-head">常见问题</div>
        <div class="faq-list">
          <button
            v-for="f in faqs"
            :key="f.id"
            class="faq-item"
            :title="f.answer"
            @click="askFaq(f)"
          >{{ f.question }}</button>
        </div>
      </el-card>

      <el-card class="body-card">
        <div ref="scroller" class="scroller">
          <div class="chat-stage">
            <!-- 现代 AI 欢迎页：有可点击的推荐问题/FAQ 卡片，一进来就知道怎么问 -->
            <div v-if="!messages.length" class="welcome">
              <div class="welcome-icon"><el-icon><Reading /></el-icon></div>
              <h2 class="welcome-title">有什么可以帮您？</h2>
              <p class="welcome-sub">{{ emptyHint }}</p>
              <div class="prompt-grid">
                <button
                  v-for="item in welcomePrompts"
                  :key="item.text"
                  type="button"
                  class="prompt-card"
                  @click="pickWelcomePrompt(item)"
                >
                  <span class="prompt-tag">{{ item.tag }}</span>
                  <span class="prompt-text">{{ item.text }}</span>
                </button>
              </div>
              <div class="welcome-tip">支持多轮上下文追问，例如继续问「那病假呢？」或「经理级标准是多少？」</div>
            </div>

            <div v-if="convHasOlder" class="older-wrap">
              <el-button text size="small" :loading="olderLoading" @click="loadOlderMessages">
                加载更早的消息
              </el-button>
            </div>

            <MessageBubble
              v-for="(m, i) in messages"
              :key="m.id != null ? 's' + m.id : 'l' + i"
              :message="m"
              :phase-text="PHASE_TEXT"
              @open-source="openSource"
              @feedback-up="(msg) => sendFeedback(msg, 'up')"
              @feedback-down="handleFeedbackDown"
            />

            <div v-if="asking" class="msg assistant">
              <div class="ai-avatar-sm">AI</div>
              <div class="bubble agent-bubble asking">
                <span class="dot" />
                <span class="dot" />
                <span class="dot" />
                {{ mode === 'agent' ? 'Agent 正在多步推理…' : '正在检索并生成…' }}
              </div>
            </div>
          </div>
        </div>
      </el-card>

      <FeedbackDialog
        :open="feedbackPending != null"
        @confirm="confirmDownFeedback"
        @cancel="feedbackPending = null"
      />

      <SourceDrawer
        :detail="sourceDetail"
        :loading="sourceLoading"
        @close="sourceDetail = null"
        @navigate="navigateSourceChunk"
      />

      <!-- 现代悬浮胶囊 AI 输入框 -->
      <div class="composer-wrap">
        <div class="composer">
          <el-input
            v-model="query"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 5 }"
            resize="none"
            class="composer-input"
            placeholder="输入你的问题，Enter 发送（Shift+Enter 换行）…"
            @keydown.enter.exact.prevent="ask"
          />
          <div class="composer-foot">
            <div class="foot-hint">
              <template v-if="currentConvId">
                当前会话 #{{ currentConvId }} · 支持多轮上下文追问
              </template>
              <template v-else>首次提问将自动创建新对话 · 回答附带可核对原文引用</template>
            </div>
            <div class="composer-actions">
              <el-button
                v-if="asking"
                type="danger"
                plain
                size="small"
                round
                @click="abortStream"
              >
                <el-icon style="margin-right: 4px"><VideoPause /></el-icon>
                停止
              </el-button>
              <el-button
                type="primary"
                size="default"
                round
                class="send-btn"
                :loading="asking"
                :disabled="!canAsk"
                @click="ask"
              >
                <el-icon v-if="!asking" style="margin-right: 4px"><Promotion /></el-icon>
                发送
              </el-button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.chat-page {
  display: flex;
  gap: 12px;
  height: 100%;
}
.side {
  width: 220px;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}
.main-col {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.head-card,
.input-card,
.body-card {
  min-height: 0;
}
.head-card :deep(.el-card__body),
.input-card :deep(.el-card__body) {
  padding: 12px 16px;
}
.head-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.mode-hint {
  margin-top: 8px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
  line-height: 1.6;
}
.body-card {
  flex: 1;
  overflow: hidden;
}
.body-card :deep(.el-card__body) {
  height: 100%;
  padding: 0;
  overflow: hidden;
}
.scroller {
  height: 100%;
  overflow-y: auto;
  padding: 20px 24px;
  box-sizing: border-box;
  background: #fafbfe;
}
.chat-stage {
  max-width: 860px;
  margin: 0 auto;
}
.welcome {
  max-width: 680px;
  margin: 34px auto 16px;
  text-align: center;
}
.welcome-icon {
  width: 52px;
  height: 52px;
  margin: 0 auto 14px;
  border-radius: 16px;
  background: linear-gradient(135deg, #4f46e5 0%, #6366f1 100%);
  color: #ffffff;
  font-size: 25px;
  display: grid;
  place-items: center;
  box-shadow: 0 10px 24px rgba(79, 70, 229, 0.25);
}
.welcome-title {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  letter-spacing: -0.02em;
}
.welcome-sub {
  margin: 8px 0 24px;
  font-size: 13.5px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
}
.prompt-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  text-align: left;
}
@media (max-width: 720px) {
  .prompt-grid {
    grid-template-columns: 1fr;
  }
}
.prompt-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 13px 15px;
  border-radius: 12px;
  border: 1px solid var(--el-border-color-lighter);
  background: #ffffff;
  cursor: pointer;
  text-align: left;
  box-shadow: var(--ekb-shadow-xs);
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.12s ease;
}
.prompt-card:hover {
  border-color: var(--el-color-primary-light-5);
  box-shadow: 0 6px 18px rgba(79, 70, 229, 0.1);
  transform: translateY(-1px);
}
.prompt-tag {
  align-self: flex-start;
  font-size: 11px;
  font-weight: 600;
  color: var(--el-color-primary);
  background: #eef2ff;
  padding: 2px 8px;
  border-radius: 999px;
}
.prompt-text {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--el-text-color-primary);
  line-height: 1.5;
}
.welcome-tip {
  margin-top: 18px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.ai-avatar-sm {
  width: 32px;
  height: 32px;
  flex: none;
  border-radius: 10px;
  background: linear-gradient(135deg, #4f46e5 0%, #6366f1 100%);
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  display: grid;
  place-items: center;
  margin-right: 10px;
}
.composer-wrap {
  flex: none;
}
.composer {
  max-width: 860px;
  margin: 0 auto;
  background: #ffffff;
  border: 1.5px solid var(--el-border-color-light);
  border-radius: 16px;
  padding: 10px 14px 10px;
  box-shadow: var(--ekb-shadow-sm);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}
.composer:focus-within {
  border-color: var(--el-color-primary);
  box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.12), var(--ekb-shadow-sm);
}
.composer-input :deep(.el-textarea__inner) {
  border: none !important;
  box-shadow: none !important;
  padding: 4px 2px !important;
  background: transparent !important;
  font-size: 14px;
  line-height: 1.6;
}
.composer-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 6px;
  padding-top: 8px;
  border-top: 1px solid var(--el-border-color-lighter);
}
.composer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.send-btn {
  padding: 8px 18px !important;
}
.older-wrap {
  display: flex;
  justify-content: center;
  margin-bottom: 8px;
}
.empty-tips {
  margin-top: 8px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  line-height: 1.9;
}
.tips-note {
  font-size: var(--el-font-size-extra-small);
}
.msg {
  display: flex;
  margin-bottom: 14px;
}
.msg.assistant {
  justify-content: flex-start;
}
.bubble {
  max-width: 82%;
  padding: 10px 14px;
  border-radius: 10px;
  font-size: 14px;
  line-height: 1.75;
}
.agent-bubble {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
}
.asking {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--el-text-color-secondary);
}
.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--el-color-primary);
  animation: bounce 1.2s infinite ease-in-out;
}
.dot:nth-child(2) {
  animation-delay: 0.15s;
}
.dot:nth-child(3) {
  animation-delay: 0.3s;
}
@keyframes bounce {
  0%,
  80%,
  100% {
    transform: translateY(0);
    opacity: 0.4;
  }
  40% {
    transform: translateY(-5px);
    opacity: 1;
  }
}
.mock-bar {
  flex: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 6px 10px;
  border: 1px dashed var(--el-color-warning);
  border-radius: 6px;
  background: var(--el-fill-color-lighter);
  font-size: var(--el-font-size-extra-small);
}
.mock-bar-label {
  font-weight: 600;
  color: var(--el-color-warning);
}
.mock-btn {
  padding: 2px 8px;
  border: 1px solid var(--el-border-color);
  border-radius: 4px;
  background: var(--el-bg-color);
  cursor: pointer;
  font-size: var(--el-font-size-extra-small);
}
.mock-btn.on {
  border-color: var(--el-color-warning);
  color: var(--el-color-warning);
  font-weight: 600;
}
.mock-btn.off {
  color: var(--el-text-color-secondary);
}
.mock-bar-hint {
  color: var(--el-text-color-secondary);
  margin-left: 4px;
}
.input-row {
  display: flex;
  gap: 10px;
  align-items: flex-end;
}
.foot-hint {
  margin-top: 6px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.faq-card :deep(.el-card__body) {
  padding: 10px 16px;
}
.faq-head {
  margin-bottom: 8px;
  font-size: var(--el-font-size-extra-small);
  font-weight: 600;
  color: var(--el-text-color-regular);
}
.faq-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.faq-item {
  max-width: 240px;
  padding: 5px 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 14px;
  background: var(--el-bg-color);
  color: var(--el-text-color-regular);
  font-size: var(--el-font-size-extra-small);
  line-height: 1.6;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.faq-item:hover {
  border-color: var(--el-color-primary);
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
</style>
