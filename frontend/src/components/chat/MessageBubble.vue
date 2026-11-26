<script setup>
import { computed } from 'vue'
import { ElMessage } from 'element-plus'

import AgentTrace from './AgentTrace.vue'
import { answerModeTag } from '../../utils/answerMode'
import { sourceOriginLabel, sourceScoreText } from '../../utils/exportMarkdown'
import { renderAnswerMarkdown } from '../../utils/markdown'

const props = defineProps({
  message: { type: Object, required: true },
  phaseText: { type: Object, default: () => ({}) },
})

const emit = defineEmits(['open-source', 'feedback-up', 'feedback-down'])

const renderedHtml = computed(() =>
  renderAnswerMarkdown(props.message.data?.answer || '', props.message.data?.sources || [])
)

function onAnswerClick(event) {
  const btn = event.target?.closest?.('[data-cite]')
  if (!btn) return
  const idx = Number(btn.getAttribute('data-cite'))
  const source = (props.message.data?.sources || []).find((s) => Number(s.index) === idx)
  if (source) emit('open-source', source)
}

async function copyAnswer() {
  const text = props.message.data?.answer || ''
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制回答内容')
  } catch {
    ElMessage.warning('浏览器限制了剪贴板访问，请手动复制')
  }
}
</script>

<template>
  <div class="msg" :class="message.role">
    <template v-if="message.role === 'user'">
      <div class="bubble user-bubble">{{ message.content }}</div>
    </template>

    <template v-else>
      <div class="ai-avatar" title="企业知识库智能 Agent">AI</div>
      <div class="bubble agent-bubble">
        <template v-if="message.error">
          <span class="err">{{ message.content }}</span>
        </template>

        <template v-else>
          <div class="answer-wrap" @click="onAnswerClick">
            <div class="answer md-body" v-html="renderedHtml" />
            <span v-if="message.streaming && (message.mode === 'rag' || message.data.answer)" class="caret" />
          </div>

          <div v-if="message.streaming && message.phase && message.mode === 'agent'" class="stream-hint">
            {{ phaseText[message.phase] || message.phase }}
          </div>
          <div v-if="message.retrying" class="stream-hint">
            连接中断，正在重新获取完整答案…
          </div>
          <div v-if="message.interrupted" class="stream-note">
            生成中断，本次未存入历史（半截答案不进历史，免得影响后续追问）
          </div>
          <div v-else-if="message.stopped" class="stream-note">
            已停止生成（本次回答可能未存入历史）
          </div>
          <div v-else-if="message.cutoff" class="stream-note">
            连接中断，回答可能不完整（已生成的部分多半已经存进历史了）
          </div>
          <div v-else-if="message.unsaved" class="stream-note">
            答案已完整返回，但这次没能存入历史
          </div>
          <div v-else-if="message.recovered" class="stream-note">
            流式连接中断过一次，这条答案是用普通模式补取的（完整，已存入历史）
          </div>
          <div v-if="message.data.finish_reason === 'length'" class="stream-note">
            答案达到长度上限被截断，后面的内容没生成完 —— 换个问法或让他分段回答
          </div>

          <!-- 元信息 -->
          <div class="meta">
            <el-tag
              v-if="message.data.answer_mode"
              size="small"
              :type="answerModeTag(message.data.answer_mode).type"
            >
              {{ answerModeTag(message.data.answer_mode).text }}
            </el-tag>
            <el-tag v-if="message.data.redacted" size="small" type="warning">资料已无权访问</el-tag>
            <el-tag v-else-if="message.data.answer_mode === 'catalog'" size="small" type="info">
              系统文档清单
            </el-tag>
            <el-tag v-else-if="message.data.hit === null" size="small" type="info">检索中…</el-tag>
            <el-tag v-else size="small" :type="message.data.hit ? 'success' : 'info'">
              {{ message.data.hit ? '有资料依据' : '未使用知识库资料' }}
            </el-tag>
            <span v-if="message.mode === 'rag' && !message.data.redacted">
              重排：{{ message.data.reranked ? '已重排' : '未重排' }}
            </span>
            <span v-if="message.mode === 'agent' && message.data.iterations > 0">
              检索轮数：{{ message.data.iterations }}
            </span>
            <span v-if="message.data.model">模型：{{ message.data.model }}</span>
            <span v-if="message.data.usage">tokens：{{ message.data.usage.total_tokens }}</span>
            <span v-if="message.data.elapsed_ms != null">耗时：{{ message.data.elapsed_ms }}ms</span>
            <span v-if="message.data.searched_kb_ids?.length">
              检索范围：{{ message.data.searched_kb_ids.join('、') }}
            </span>
            <span v-else-if="message.data.searched_kb_ids === null">检索范围：全部库（管理员不受限）</span>
            <span v-if="message.data.skipped_orphans">
              ⚠ 跳过孤儿向量 {{ message.data.skipped_orphans }} 条
            </span>
          </div>

          <!-- 复制 & 实时/历史反馈 -->
          <div v-if="!message.streaming" class="feedback">
            <el-button
              v-if="message.data.answer"
              size="small"
              text
              type="info"
              @click="copyAnswer"
            >复制</el-button>
            <template v-if="message.id != null">
              <el-button
                size="small"
                text
                :type="message.myFeedback === 'up' ? 'success' : 'info'"
                @click="emit('feedback-up', message)"
              >有用</el-button>
              <el-button
                size="small"
                text
                :type="message.myFeedback === 'down' ? 'danger' : 'info'"
                @click="emit('feedback-down', message)"
              >没用</el-button>
              <span v-if="message.myFeedback" class="feedback-done">
                {{ message.myFeedback === 'up' ? '已赞' : '已踩' }}
              </span>
            </template>
          </div>

          <AgentTrace v-if="message.mode === 'agent'" :steps="message.data.steps || []" />

          <!-- 引用来源 -->
          <div v-if="message.data.sources?.length" class="sources">
            <div class="sources-title">引用来源（点击 [n] 查看完整原文或下载文档）</div>
            <div v-for="s in message.data.sources" :key="s.chunk_id" class="source">
              <div class="source-head">
                <el-tag
                  size="small"
                  type="primary"
                  class="cite-tag"
                  title="点击查看完整原文"
                  @click="emit('open-source', s)"
                >[{{ s.index }}]</el-tag>
                <span class="doc-name">{{ s.document_name }}</span>
                <span v-if="s.page_number != null" class="page">第 {{ s.page_number }} 页</span>
                <span class="score">{{ sourceScoreText(s.score, s.retrieval_path) }}</span>
                <el-tag
                  v-if="sourceOriginLabel(s)"
                  size="small"
                  type="warning"
                  class="origin-tag"
                  title="该段文字由视觉模型从扫描页转录，可能存在识别错误"
                >{{ sourceOriginLabel(s) }}</el-tag>
              </div>
              <div class="snippet">{{ s.snippet }}</div>
            </div>
          </div>
        </template>
      </div>
    </template>
  </div>
</template>

<style scoped>
.msg {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 18px;
}
.msg.user {
  justify-content: flex-end;
}
.msg.assistant {
  justify-content: flex-start;
}
.ai-avatar {
  width: 32px;
  height: 32px;
  flex: none;
  border-radius: 10px;
  background: linear-gradient(135deg, #4f46e5 0%, #6366f1 100%);
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.02em;
  display: grid;
  place-items: center;
  box-shadow: 0 3px 8px rgba(79, 70, 229, 0.24);
  margin-top: 2px;
}
.bubble {
  max-width: min(86%, 760px);
  padding: 12px 16px;
  border-radius: 14px;
  font-size: 14px;
  line-height: 1.75;
}
.user-bubble {
  background: linear-gradient(135deg, #4f46e5 0%, #6366f1 100%);
  color: #ffffff;
  border-radius: 16px 16px 4px 16px;
  box-shadow: 0 4px 12px rgba(79, 70, 229, 0.2);
  white-space: pre-wrap;
  word-break: break-word;
}
.agent-bubble {
  flex: 1;
  max-width: calc(100% - 42px);
  background: #ffffff;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px 16px 16px 16px;
  box-shadow: var(--ekb-shadow-xs);
  padding: 14px 18px;
}
.answer-wrap {
  word-break: break-word;
}
.md-body :deep(p) {
  margin: 0 0 8px;
}
.md-body :deep(p:last-child) {
  margin-bottom: 0;
}
.md-body :deep(ul),
.md-body :deep(ol) {
  margin: 4px 0 8px;
  padding-left: 20px;
}
.md-body :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
  overflow-x: auto;
  font-size: 13px;
  line-height: 1.55;
}
.md-body :deep(code) {
  padding: 1px 4px;
  border-radius: 4px;
  background: var(--el-fill-color-light);
  font-size: 0.92em;
}
.md-body :deep(pre code) {
  padding: 0;
  background: transparent;
}
.md-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 8px 0;
  font-size: 13px;
}
.md-body :deep(th),
.md-body :deep(td) {
  border: 1px solid var(--el-border-color-lighter);
  padding: 5px 8px;
  text-align: left;
}
.md-body :deep(th) {
  background: var(--el-fill-color-lighter);
}
.md-body :deep(blockquote) {
  margin: 6px 0;
  padding: 4px 10px;
  border-left: 3px solid var(--el-color-primary-light-5);
  color: var(--el-text-color-secondary);
}
.md-body :deep(.inline-cite) {
  display: inline-flex;
  align-items: center;
  padding: 0 5px;
  margin: 0 2px;
  border: 1px solid var(--el-color-primary-light-5);
  border-radius: 4px;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-size: 12px;
  line-height: 1.5;
  cursor: pointer;
  vertical-align: baseline;
}
.md-body :deep(.inline-cite:hover) {
  background: var(--el-color-primary);
  color: var(--el-color-white);
}
.caret {
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-left: 2px;
  vertical-align: text-bottom;
  background: var(--el-color-primary);
  animation: caret-blink 1s steps(2, start) infinite;
}
@keyframes caret-blink {
  to {
    visibility: hidden;
  }
}
.stream-note {
  margin-top: 6px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-color-warning);
}
.stream-hint {
  margin-top: 6px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.err {
  color: var(--el-color-danger);
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--el-border-color-lighter);
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.feedback {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
}
.feedback-done {
  margin-left: 4px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.sources {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--el-border-color-lighter);
}
.sources-title {
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
  margin-bottom: 6px;
}
.source {
  border: 1px solid var(--el-border-color-lighter);
  border-left: 3px solid var(--el-color-primary-light-3);
  border-radius: 8px;
  background: #fafbff;
  padding: 8px 12px;
  margin-bottom: 8px;
}
.source-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--el-font-size-extra-small);
  flex-wrap: wrap;
}
.cite-tag {
  cursor: pointer;
}
.doc-name {
  font-weight: 600;
}
.page,
.score {
  color: var(--el-text-color-secondary);
}
.snippet {
  margin-top: 4px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-regular);
  line-height: 1.7;
}
</style>
