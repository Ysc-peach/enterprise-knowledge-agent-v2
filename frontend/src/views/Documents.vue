<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import { documentApi, jobApi, knowledgeApi } from '../api'

const route = useRoute()

const kbList = ref([])
const kbId = ref(null)
const loading = ref(false)
const rows = ref([])

const chunkVisible = ref(false)
const chunkDoc = ref(null)
const chunks = ref([])
const chunkLoading = ref(false)

// ---- 异步批量向量化进度 ----
const batchJob = ref(null)
let jobTimer = null

// ---- 版本/时效治理弹窗 ----
const govVisible = ref(false)
const govDoc = ref(null)
const govSaving = ref(false)
const govForm = reactive({
  version_tag: '',
  effective_date: '',
  superseded_by_id: null,
})

// ---- 带版本信息的上传弹窗 ----
const uploadDialogVisible = ref(false)
const uploadMeta = reactive({
  version_tag: '',
  effective_date: '',
  supersede_document_id: null,
  force: false,
})
const pendingFile = ref(null)
const uploading = ref(false)

const STATUS_TEXT = {
  pending: '待处理',
  processing: '处理中',
  completed: '已完成',
  failed: '失败',
}
const STATUS_TYPE = {
  pending: 'info',
  processing: 'warning',
  completed: 'success',
  failed: 'danger',
}
const VEC_TEXT = {
  none: '未向量化',
  processing: '向量化中',
  indexed: '已向量化',
  failed: '向量化失败',
}
const VEC_TYPE = {
  none: 'info',
  processing: 'warning',
  indexed: 'success',
  failed: 'danger',
}

const canWrite = computed(() => {
  const kb = kbList.value.find((k) => k.id === kbId.value)
  if (!kb) return false
  return kb.my_permission === 'write' || kb.my_permission === 'admin'
})

const successorCandidates = computed(() => {
  if (!govDoc.value) return []
  return rows.value.filter((d) => d.id !== govDoc.value.id)
})

function formatSize(bytes) {
  if (bytes == null) return '-'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

async function loadKbList() {
  const body = await knowledgeApi.list()
  kbList.value = body.data || []
  const fromQuery = Number(route.query.kb)
  if (fromQuery && kbList.value.some((k) => k.id === fromQuery)) kbId.value = fromQuery
  else if (kbList.value.length && !kbId.value) kbId.value = kbList.value[0].id
}

async function loadDocs() {
  if (!kbId.value) {
    rows.value = []
    return
  }
  loading.value = true
  try {
    const body = await documentApi.list(kbId.value)
    rows.value = body.data || []
    schedulePolling()
  } catch {
    rows.value = []
  } finally {
    loading.value = false
  }
}

// ---------- 状态轮询 ----------
let timer = null
let polls = 0
const MAX_POLLS = 30

function hasPending() {
  return rows.value.some(
    (d) =>
      d.status === 'pending' ||
      d.status === 'processing' ||
      d.vector_status === 'processing'
  )
}

function schedulePolling() {
  if (timer) return
  if (!hasPending()) return
  polls = 0
  timer = setInterval(async () => {
    polls += 1
    if (polls > MAX_POLLS) {
      stopPolling()
      return
    }
    try {
      const body = await documentApi.list(kbId.value)
      rows.value = body.data || []
    } catch {
      /* 单次失败忽略，继续下一次 */
    }
    if (!hasPending()) stopPolling()
  }, 2000)
}

function stopPolling() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

function stopJobPolling() {
  if (jobTimer) {
    clearInterval(jobTimer)
    jobTimer = null
  }
}

function pollBatchJob(jobId) {
  stopJobPolling()
  jobTimer = setInterval(async () => {
    try {
      const body = await jobApi.detail(jobId)
      batchJob.value = body.data
      if (batchJob.value.status === 'succeeded' || batchJob.value.status === 'failed') {
        stopJobPolling()
        if (batchJob.value.status === 'succeeded') {
          const vecCount = batchJob.value.result?.vectorized ?? 0
          ElMessage.success(`批量向量化完成：写入 ${vecCount} 条向量`)
        } else {
          ElMessage.error(batchJob.value.error_msg || '批量向量化失败')
        }
        await loadDocs()
      }
    } catch {
      stopJobPolling()
    }
  }, 1500)
}

async function onKbChange() {
  stopPolling()
  stopJobPolling()
  batchJob.value = null
  await loadDocs()
}

// ---------- 上传 ----------
const uploadAccept = ref('.pdf,.txt,.md,.markdown,.docx')

async function loadUploadConfig() {
  try {
    const body = await documentApi.uploadConfig()
    const exts = body.data?.allowed_extensions
    if (Array.isArray(exts) && exts.length) {
      uploadAccept.value = exts.map((e) => `.${e}`).join(',')
    }
  } catch {
    /* 保持兜底清单 */
  }
}

async function customUpload(options) {
  const file = options.file
  try {
    await documentApi.upload(kbId.value, file)
    ElMessage.success(`「${file.name}」已上传，正在后台解析`)
    await loadDocs()
  } catch (e) {
    // 命中同库 SHA256 去重（409）：提供一键强制上传入口
    if (e?.status === 409 || e?.code === 40900) {
      try {
        await ElMessageBox.confirm(
          `${e.message}\n\n是否仍要强制重复上传该文件？`,
          '检测到重复文档',
          { type: 'warning', confirmButtonText: '强制上传', cancelButtonText: '取消' }
        )
        await documentApi.upload(kbId.value, file, { force: true })
        ElMessage.success(`「${file.name}」已强制上传，正在后台解析`)
        await loadDocs()
      } catch {
        /* 取消或失败 */
      }
    }
  }
}

function openUploadDialog(supersedeDoc = null) {
  pendingFile.value = null
  uploadMeta.version_tag = ''
  uploadMeta.effective_date = ''
  uploadMeta.supersede_document_id = supersedeDoc ? supersedeDoc.id : null
  uploadMeta.force = false
  uploadDialogVisible.value = true
}

function onDialogFileChange(uploadFile) {
  pendingFile.value = uploadFile.raw || null
}

async function submitUploadDialog() {
  if (!pendingFile.value) {
    ElMessage.warning('请先选择文件')
    return
  }
  uploading.value = true
  try {
    await documentApi.upload(kbId.value, pendingFile.value, {
      version_tag: uploadMeta.version_tag.trim() || undefined,
      effective_date: uploadMeta.effective_date || undefined,
      supersede_document_id: uploadMeta.supersede_document_id || undefined,
      force: uploadMeta.force,
    })
    ElMessage.success(`「${pendingFile.value.name}」已上传，正在后台解析`)
    uploadDialogVisible.value = false
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  } finally {
    uploading.value = false
  }
}

// ---------- 操作 ----------
async function vectorizeOne(row) {
  try {
    const body = await documentApi.vectorize(row.id)
    ElMessage.success(`已写入 ${body.data?.vectorized ?? 0} 条向量`)
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  }
}

async function retryDoc(row) {
  try {
    await documentApi.retry(row.id)
    ElMessage.success(`「${row.filename}」已重新入队解析`)
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  }
}

async function downloadDoc(row) {
  try {
    await documentApi.download(row.id, row.filename)
  } catch (e) {
    ElMessage.error(e?.message || '下载失败')
  }
}

async function vectorizeAll() {
  try {
    await ElMessageBox.confirm(
      '会在后台异步把该知识库下所有「已完成」的文档重新向量化，可实时查看进度。',
      '批量向量化',
      { type: 'info' }
    )
  } catch {
    return
  }
  try {
    const body = await knowledgeApi.vectorizeAsync(kbId.value)
    batchJob.value = body.data
    ElMessage.success('批量向量化任务已入队')
    if (batchJob.value?.status === 'succeeded') {
      const vecCount = batchJob.value.result?.vectorized ?? 0
      ElMessage.success(`批量向量化完成：写入 ${vecCount} 条向量`)
      await loadDocs()
    } else if (batchJob.value?.id) {
      pollBatchJob(batchJob.value.id)
    }
  } catch {
    /* 拦截器已提示 */
  }
}

function openGov(row) {
  govDoc.value = row
  govForm.version_tag = row.version_tag || ''
  govForm.effective_date = row.effective_date || ''
  govForm.superseded_by_id = row.superseded_by_id || null
  govVisible.value = true
}

async function saveGovMetadata() {
  if (!govDoc.value) return
  govSaving.value = true
  try {
    await documentApi.updateMetadata(govDoc.value.id, {
      version_tag: govForm.version_tag.trim() || null,
      effective_date: govForm.effective_date || null,
    })
    if (
      govForm.superseded_by_id &&
      govForm.superseded_by_id !== govDoc.value.superseded_by_id
    ) {
      await documentApi.supersede(govDoc.value.id, govForm.superseded_by_id)
    }
    ElMessage.success('版本与时效信息已保存')
    govVisible.value = false
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  } finally {
    govSaving.value = false
  }
}

async function toggleRetire(row) {
  const toRetire = !row.retired_at
  try {
    await ElMessageBox.confirm(
      toRetire
        ? `废止「${row.filename}」后，检索与问答将自动屏蔽该文档（历史记录保留）。确定继续？`
        : `恢复「${row.filename}」为现行文档，使其重新参与检索？`,
      toRetire ? '废止文档' : '恢复文档',
      { type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await documentApi.retire(row.id, toRetire)
    ElMessage.success(toRetire ? '已废止' : '已恢复现行')
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  }
}

async function openChunks(row) {
  chunkDoc.value = row
  chunkVisible.value = true
  chunkLoading.value = true
  try {
    const body = await documentApi.chunks(row.id)
    chunks.value = body.data || []
  } catch {
    chunks.value = []
  } finally {
    chunkLoading.value = false
  }
}

async function removeDoc(row) {
  try {
    await ElMessageBox.confirm(
      `删除「${row.filename}」会同时删掉它的切分块、向量和原文件。确定继续？`,
      '提示',
      { type: 'warning', confirmButtonText: '确认删除' }
    )
  } catch {
    return
  }
  try {
    await documentApi.remove(row.id)
    ElMessage.success('已删除')
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  }
}

onMounted(async () => {
  try {
    await loadUploadConfig()
    await loadKbList()
    await loadDocs()
  } catch {
    /* 拦截器已提示 */
  }
})

onUnmounted(() => {
  stopPolling()
  stopJobPolling()
})
</script>

<template>
  <el-card>
    <template #header>
      <div class="card-head">
        <div class="left">
          <span>文档</span>
          <el-select v-model="kbId" placeholder="选择知识库" style="width: 220px" @change="onKbChange">
            <el-option v-for="kb in kbList" :key="kb.id" :label="kb.name" :value="kb.id" />
          </el-select>
        </div>
        <div class="right">
          <el-button :loading="loading" @click="loadDocs">刷新</el-button>
          <el-button :disabled="!canWrite || !kbId" @click="vectorizeAll">批量向量化</el-button>
          <el-button :disabled="!canWrite || !kbId" @click="openUploadDialog()">版本上传</el-button>
          <el-upload
            :show-file-list="false"
            :http-request="customUpload"
            :disabled="!canWrite || !kbId"
            :accept="uploadAccept"
          >
            <el-button type="primary" :disabled="!canWrite || !kbId">快速上传</el-button>
          </el-upload>
        </div>
      </div>
    </template>

    <el-alert
      v-if="kbId && !canWrite"
      type="info"
      :closable="false"
      show-icon
      title="你对这个知识库只有只读权限，可下载原文件与查看切块，无法上传或修改文档"
      style="margin-bottom: 12px"
    />

    <el-alert
      v-if="batchJob"
      :type="batchJob.status === 'failed' ? 'error' : batchJob.status === 'succeeded' ? 'success' : 'info'"
      show-icon
      :closable="batchJob.status === 'succeeded' || batchJob.status === 'failed'"
      style="margin-bottom: 12px"
      @close="batchJob = null"
    >
      <template #title>
        批量向量化任务 #{{ batchJob.id }}：{{ batchJob.status }}（{{ batchJob.stage }} · {{ batchJob.progress }}%）
      </template>
      <el-progress
        v-if="batchJob.status === 'queued' || batchJob.status === 'running'"
        :percentage="batchJob.progress"
        :stroke-width="6"
        style="margin-top: 6px; max-width: 360px"
      />
    </el-alert>

    <el-table v-loading="loading" :data="rows" stripe>
      <el-table-column prop="id" label="ID" width="64" />
      <el-table-column label="文件名与版本" min-width="220">
        <template #default="{ row }">
          <div class="doc-name-line">
            <span class="doc-name" :class="{ retired: !row.is_current }" :title="row.filename">
              {{ row.filename }}
            </span>
            <el-tag v-if="row.version_tag" size="small" effect="plain">{{ row.version_tag }}</el-tag>
            <el-tag v-if="row.retired_at" size="small" type="info">已废止</el-tag>
            <el-tag v-else-if="row.superseded_by_id" size="small" type="warning">
              已被 #{{ row.superseded_by_id }} 取代
            </el-tag>
          </div>
          <div v-if="row.effective_date" class="doc-sub">生效日期：{{ row.effective_date }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="file_type" label="类型" width="70" />
      <el-table-column label="大小" width="90">
        <template #default="{ row }">{{ formatSize(row.file_size) }}</template>
      </el-table-column>
      <el-table-column label="解析状态" width="96">
        <template #default="{ row }">
          <el-tooltip v-if="row.status === 'failed'" :content="row.error_msg || '未知原因'" placement="top">
            <el-tag size="small" type="danger">失败</el-tag>
          </el-tooltip>
          <el-tag v-else size="small" :type="STATUS_TYPE[row.status] || 'info'">
            {{ STATUS_TEXT[row.status] || row.status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="向量状态" width="104">
        <template #default="{ row }">
          <el-tag size="small" :type="VEC_TYPE[row.vector_status] || 'info'">
            {{ VEC_TEXT[row.vector_status] || row.vector_status || '未向量化' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="chunk_count" label="切块" width="68" />
      <el-table-column label="操作" width="330" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" :disabled="row.chunk_count === 0" @click="openChunks(row)">切块</el-button>
          <el-button link type="primary" @click="downloadDoc(row)">下载</el-button>
          <el-button
            v-if="canWrite && (row.status === 'failed' || row.status === 'pending')"
            link
            type="warning"
            @click="retryDoc(row)"
          >重试</el-button>
          <el-button
            v-if="canWrite"
            link
            type="primary"
            :disabled="row.status !== 'completed'"
            @click="vectorizeOne(row)"
          >向量化</el-button>
          <el-button v-if="canWrite" link type="primary" @click="openGov(row)">版本/时效</el-button>
          <el-button v-if="canWrite" link type="warning" @click="toggleRetire(row)">
            {{ row.retired_at ? '恢复' : '废止' }}
          </el-button>
          <el-button v-if="canWrite" link type="danger" @click="removeDoc(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-empty v-if="!loading && !rows.length" description="这个知识库还没有文档" />

    <!-- 版本/时效治理弹窗 -->
    <el-dialog v-model="govVisible" :title="`版本与时效 · ${govDoc?.filename || ''}`" width="480px">
      <el-form label-width="92px">
        <el-form-item label="版本标签">
          <el-input v-model="govForm.version_tag" placeholder="如：2025修订 / v2.0（留空清空）" maxlength="64" />
        </el-form-item>
        <el-form-item label="生效日期">
          <el-date-picker
            v-model="govForm.effective_date"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="选择制度生效日期"
            clearable
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="被新版取代">
          <el-select
            v-model="govForm.superseded_by_id"
            placeholder="可选：指定取代本文档的新版"
            clearable
            filterable
            style="width: 100%"
          >
            <el-option
              v-for="d in successorCandidates"
              :key="d.id"
              :label="`#${d.id} ${d.filename}${d.version_tag ? ' (' + d.version_tag + ')' : ''}`"
              :value="d.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <div class="gov-actions">
        <el-button link type="primary" @click="govVisible = false; openUploadDialog(govDoc)">
          直接上传新版并自动取代本文档 →
        </el-button>
      </div>
      <template #footer>
        <el-button @click="govVisible = false">取消</el-button>
        <el-button type="primary" :loading="govSaving" @click="saveGovMetadata">保存</el-button>
      </template>
    </el-dialog>

    <!-- 版本上传弹窗 -->
    <el-dialog v-model="uploadDialogVisible" title="上传文档（含版本与时效元数据）" width="500px">
      <el-form label-width="96px">
        <el-form-item label="选择文件" required>
          <el-upload
            :auto-upload="false"
            :limit="1"
            :accept="uploadAccept"
            :on-change="onDialogFileChange"
            :on-remove="() => (pendingFile = null)"
          >
            <el-button>选取文件</el-button>
          </el-upload>
        </el-form-item>
        <el-form-item label="版本标签">
          <el-input v-model="uploadMeta.version_tag" placeholder="如：2025修订" maxlength="64" />
        </el-form-item>
        <el-form-item label="生效日期">
          <el-date-picker
            v-model="uploadMeta.effective_date"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="可选"
            clearable
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="取代旧文档">
          <el-select
            v-model="uploadMeta.supersede_document_id"
            placeholder="可选：上传成功后自动将旧文档标为被取代"
            clearable
            filterable
            style="width: 100%"
          >
            <el-option
              v-for="d in rows"
              :key="d.id"
              :label="`#${d.id} ${d.filename}${d.version_tag ? ' (' + d.version_tag + ')' : ''}`"
              :value="d.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="强制上传">
          <el-switch v-model="uploadMeta.force" />
          <span class="sub-hint">跳过同库 SHA256 内容去重校验</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="uploadDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUploadDialog">开始上传</el-button>
      </template>
    </el-dialog>

    <!-- 切块预览 -->
    <el-drawer v-model="chunkVisible" :title="`切块预览 · ${chunkDoc?.filename || ''}`" size="640px">
      <div v-loading="chunkLoading">
        <el-alert
          v-if="chunkDoc?.file_type === 'txt' || chunkDoc?.file_type === 'md' || chunkDoc?.file_type === 'markdown'"
          type="info"
          :closable="false"
          title="纯文本类文档没有页码（page_number 为 null），只有 PDF 才有"
          style="margin-bottom: 12px"
        />
        <div v-for="c in chunks" :key="c.id" class="chunk">
          <div class="chunk-head">
            <span>#{{ c.chunk_index }}</span>
            <span v-if="c.page_number != null">第 {{ c.page_number }} 页</span>
            <span>{{ c.char_count }} 字</span>
          </div>
          <div class="chunk-body">{{ c.content }}</div>
        </div>
        <el-empty v-if="!chunkLoading && !chunks.length" description="没有切块" />
      </div>
    </el-drawer>
  </el-card>
</template>

<style scoped>
.left,
.right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.doc-name-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.doc-name {
  font-weight: 500;
}
.doc-name.retired {
  color: var(--el-text-color-secondary);
  text-decoration: line-through;
}
.doc-sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
}
.gov-actions {
  margin-top: 4px;
  text-align: right;
}
.sub-hint {
  margin-left: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.chunk {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.chunk-head {
  display: flex;
  gap: 14px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
  margin-bottom: 6px;
}
.chunk-body {
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
