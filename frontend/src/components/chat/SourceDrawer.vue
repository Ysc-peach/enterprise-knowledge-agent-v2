<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { documentApi } from '../../api'
import { sourceScoreText } from '../../utils/exportMarkdown'

const props = defineProps({
  detail: { type: Object, default: null },
  loading: { type: Boolean, default: false },
})

const emit = defineEmits(['close', 'navigate'])

const downloading = ref(false)
const showParent = ref(false)

watch(
  () => props.detail?.data?.id,
  () => {
    showParent.value = false
  }
)

const visible = computed({
  get: () => props.detail != null,
  set: (v) => {
    if (!v) emit('close')
  },
})

const hasParentContext = computed(() => {
  const d = props.detail?.data
  return !!(d?.parent_content && d.parent_content.trim() !== (d.content || '').trim())
})

const displayBody = computed(() => {
  const d = props.detail?.data
  if (!d) return ''
  return showParent.value && d.parent_content ? d.parent_content : d.content
})

async function downloadOriginal() {
  const data = props.detail?.data
  if (!data?.document_id) return
  downloading.value = true
  try {
    await documentApi.download(data.document_id, data.document_name || `doc-${data.document_id}`)
  } catch (e) {
    ElMessage.error(e?.message || '下载原文件失败')
  } finally {
    downloading.value = false
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="detail?.data
      ? `引用 [${detail.index}] 原文 · ${detail.data.document_name}`
      : `引用 [${detail?.index ?? ''}]`
    "
    width="680px"
  >
    <div v-if="loading" class="src-loading">加载中…</div>
    <template v-else-if="detail?.data">
      <div class="src-meta">
        <span>《{{ detail.data.document_name }}》</span>
        <el-tag v-if="detail.data.section_path" size="small" effect="plain">
          章节：{{ detail.data.section_path }}
        </el-tag>
        <span v-if="detail.data.page_number != null">第 {{ detail.data.page_number }} 页</span>
        <span>第 {{ detail.data.chunk_index + 1 }} 块</span>
        <span>{{ detail.data.char_count }} 字</span>
        <span v-if="detail.source" class="src-score">
          {{ sourceScoreText(detail.source.score, detail.source.retrieval_path) }}
        </span>
      </div>

      <div v-if="hasParentContext || detail.data.prev_chunk_id || detail.data.next_chunk_id" class="src-toolbar">
        <el-button
          v-if="hasParentContext"
          size="small"
          :type="showParent ? 'primary' : 'default'"
          plain
          @click="showParent = !showParent"
        >
          {{ showParent ? '返回当前切块' : '展开完整父章节' }}
        </el-button>
        <div class="nav-btns">
          <el-button
            size="small"
            :disabled="!detail.data.prev_chunk_id"
            @click="emit('navigate', detail.data.prev_chunk_id)"
          >← 上一块</el-button>
          <el-button
            size="small"
            :disabled="!detail.data.next_chunk_id"
            @click="emit('navigate', detail.data.next_chunk_id)"
          >下一块 →</el-button>
        </div>
      </div>

      <pre class="src-body">{{ displayBody }}</pre>
    </template>
    <template #footer>
      <el-button
        v-if="detail?.data?.document_id"
        type="primary"
        plain
        :loading="downloading"
        @click="downloadOriginal"
      >下载原文件</el-button>
      <el-button @click="emit('close')">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.src-loading {
  padding: 20px 0;
  text-align: center;
  color: var(--el-text-color-secondary);
}
.src-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.src-score {
  color: var(--el-color-primary);
}
.src-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.nav-btns {
  display: flex;
  gap: 6px;
  margin-left: auto;
}
.src-body {
  max-height: 50vh;
  overflow-y: auto;
  margin: 0;
  padding: 12px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
  font-size: 13px;
  line-height: 1.8;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
