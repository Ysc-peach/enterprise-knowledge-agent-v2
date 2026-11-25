<script setup>
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { documentApi } from '../../api'
import { sourceScoreText } from '../../utils/exportMarkdown'

const props = defineProps({
  detail: { type: Object, default: null },
  loading: { type: Boolean, default: false },
})

const emit = defineEmits(['close'])

const downloading = ref(false)

const visible = computed({
  get: () => props.detail != null,
  set: (v) => {
    if (!v) emit('close')
  },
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
    width="660px"
  >
    <div v-if="loading" class="src-loading">加载中…</div>
    <template v-else-if="detail?.data">
      <div class="src-meta">
        <span>《{{ detail.data.document_name }}》</span>
        <span v-if="detail.data.page_number != null">第 {{ detail.data.page_number }} 页</span>
        <span>第 {{ detail.data.chunk_index + 1 }} 块</span>
        <span>{{ detail.data.char_count }} 字</span>
        <span v-if="detail.source" class="src-score">
          {{ sourceScoreText(detail.source.score, detail.source.retrieval_path) }}
        </span>
      </div>
      <pre class="src-body">{{ detail.data.content }}</pre>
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
  gap: 10px;
  margin-bottom: 10px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.src-score {
  color: var(--el-color-primary);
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
