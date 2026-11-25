<script setup>
/**
 * 系统状态页（仅系统管理员）。
 *
 * 三块：依赖连通性（MySQL / Milvus / Redis）、向量库自检、最近管理动作。
 *
 * 「向量库自检」这块和知识库页的那张卡片**共用同一个接口**，但视角不同：
 * 那边嵌在"库"的上下文里（便于看到孤儿就顺手去处理），这里是系统级巡检。
 * 重复一个入口是刻意的 —— 排障时人第一个会来的地方是"系统状态"，不是"知识库"。
 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { auditApi, jobApi, systemApi, vectorApi } from '../api'
import { keywordPathView, metricOrDash, visibilityView } from '../utils/vectorHealth'

const healthLoading = ref(false)
const health = ref(null)

const vectorLoading = ref(false)
const vectorHealth = ref(null)

const jobsLoading = ref(false)
const jobs = ref([])
const jobCounts = ref({})
const jobStatusFilter = ref('')

const JOB_STATUS_TEXT = {
  queued: '排队中',
  running: '执行中',
  succeeded: '成功',
  failed: '失败',
}
const JOB_STATUS_TYPE = {
  queued: 'info',
  running: 'warning',
  succeeded: 'success',
  failed: 'danger',
}
const JOB_TYPE_TEXT = {
  ingest: '文档摄取',
  vectorize_doc: '单文档向量化',
  vectorize_kb: '整库批量向量化',
}

async function loadJobs() {
  jobsLoading.value = true
  try {
    const params = { limit: 30 }
    if (jobStatusFilter.value) params.status = jobStatusFilter.value
    const body = await jobApi.list(params)
    jobs.value = body.data?.items || []
    jobCounts.value = body.data?.counts || {}
  } catch {
    /* 忽略 */
  } finally {
    jobsLoading.value = false
  }
}

async function retryJobRow(row) {
  try {
    await jobApi.retry(row.id)
    ElMessage.success(`任务 #${row.id} 已重新入队`)
    await loadJobs()
  } catch {
    /* 拦截器已提示 */
  }
}

const auditLoading = ref(false)
const auditLogs = ref([])
const auditHasMore = ref(false)
const auditAction = ref('')      // '' = 全部
const auditActions = ref([])

const DEPS = [
  { key: 'mysql', label: 'MySQL', note: '业务数据（知识库 / 文档 / 会话）' },
  { key: 'milvus', label: 'Milvus', note: '向量库（检索用）' },
  { key: 'redis', label: 'Redis', note: '限流计数（不可用时限流降级为放行）' },
]

const allOk = computed(() => {
  if (!health.value) return false
  return DEPS.every((d) => health.value[d.key] === 'ok')
})

async function loadHealth() {
  healthLoading.value = true
  try {
    const body = await systemApi.health()
    health.value = body.data
  } catch (e) {
    // 依赖异常时 /api/health 返回 HTTP 503 + body.data（逐项状态），仍需渲染各组件红绿灯
    if (e?.data) health.value = e.data
  } finally {
    healthLoading.value = false
  }
}

async function loadVector() {
  vectorLoading.value = true
  try {
    const body = await vectorApi.health()
    vectorHealth.value = body.data
  } catch {
    /* 忽略 */
  } finally {
    vectorLoading.value = false
  }
}

// 清理孤儿向量 —— **真删 Milvus 数据、不可逆**，所以走确认框，且只在真有孤儿时
// 才出现按钮（没有条目时这个操作本来也没有意义）。
//
// ⚠️ 它此前没有 UI 入口：注释里写着"放在应急调试台里"，但调试台并没有做这个按钮，
//    页面上那句"请用应急调试台"因此是一条**指向不存在功能**的指引（而且还是死链：
//    dev 下前端在 5173、调试台在 8000，`/devtools/` 会被 vite 的 SPA fallback 接住
//    又回到前端自己）。现在补成真入口。
const purging = ref(false)

async function purgeOrphans() {
  const n = vectorHealth.value?.orphan_vector_count ?? 0
  if (!n) return
  try {
    await ElMessageBox.confirm(
      `确定清理 ${n} 条孤儿向量？`
      + '\n\n孤儿向量 = 所属知识库已删除、却还留在 Milvus 里的向量：'
      + '它们会被检索命中、白占 top_k 名额，却取不到正文。'
      + '\n\n这是真删 Milvus 数据，不可逆。',
      '清理孤儿向量',
      { type: 'warning', confirmButtonText: '确定清理', cancelButtonText: '取消' },
    )
  } catch {
    return // 用户取消
  }
  purging.value = true
  try {
    const body = await vectorApi.purgeOrphans()
    ElMessage.success(body.message || '已清理孤儿向量')
    await loadVector() // 重新自检，让数字当场变对
  } catch {
    /* 失败原因由 http 拦截器统一提示 */
  } finally {
    purging.value = false
  }
}

const AUDIT_PAGE_SIZE = 20

async function loadAudit() {
  auditLoading.value = true
  try {
    const params = { limit: AUDIT_PAGE_SIZE }
    if (auditAction.value) params.action = auditAction.value
    const body = await auditApi.list(params)
    auditLogs.value = body.data?.items || []
    auditHasMore.value = !!body.data?.has_more
  } catch {
    /* 忽略 */
  } finally {
    auditLoading.value = false
  }
}

/** 加载更多：keyset，传当前最旧那条的 id —— 不是 offset。 */
async function loadMoreAudit() {
  if (!auditLogs.value.length) return
  auditLoading.value = true
  try {
    const params = { limit: AUDIT_PAGE_SIZE, before_id: auditLogs.value[auditLogs.value.length - 1].id }
    if (auditAction.value) params.action = auditAction.value
    const body = await auditApi.list(params)
    auditLogs.value = [...auditLogs.value, ...(body.data?.items || [])]
    auditHasMore.value = !!body.data?.has_more
  } catch {
    /* 忽略 */
  } finally {
    auditLoading.value = false
  }
}

async function loadAuditActions() {
  try {
    const body = await auditApi.actions()
    auditActions.value = body.data || []
  } catch {
    /* 忽略：下拉空着也能用 */
  }
}

function loadAll() {
  loadHealth()
  loadVector()
  loadJobs()
  loadAuditActions()
  loadAudit()
}

/** 把审计的 detail 渲染成一句话，比让用户看 JSON 强 */
function detailText(row) {
  const d = row.detail || {}
  switch (row.action) {
    case 'user.role_change':
      return `角色 ${d.from} → ${d.to}`
    case 'user.create':
      return `开通为 ${d.role_code}（${d.email}）`
    case 'user.status_change':
      return d.to === 'active' ? '已启用该账号' : '已停用该账号'
    case 'user.password_reset':
      return '重置了该用户的密码（旧密码与登录态已失效）'
    case 'kb.member_grant':
      return d.previous
        ? `把 ${d.username} 的权限从 ${d.previous} 改为 ${d.permission}`
        : `授权 ${d.username}（${d.permission}）`
    case 'kb.member_revoke':
      return `移除 ${d.username}（原权限 ${d.previous}）`
    case 'kb.create':
      return d.is_public ? '创建了公开知识库' : '创建了私有知识库'
    case 'kb.delete':
      return '删除了该知识库'
    case 'kb.visibility_change':
      return `可见性 ${d.from === 'public' ? '公开' : '私有'} → ${d.to === 'public' ? '公开' : '私有'}`
    default:
      return JSON.stringify(d)
  }
}

onMounted(loadAll)
</script>

<template>
  <div class="sys">
    <el-card>
      <template #header>
        <div class="card-head">
          <span>
            依赖连通性
            <el-tag v-if="health" :type="allOk ? 'success' : 'danger'" size="small" class="head-tag">
              {{ allOk ? '全部正常' : '存在异常' }}
            </el-tag>
          </span>
          <el-button size="small" :loading="healthLoading" @click="loadAll">全部刷新</el-button>
        </div>
      </template>

      <el-empty v-if="!health && !healthLoading" description="取不到健康状态（后端没起？）" :image-size="60" />
      <div v-else class="deps">
        <div v-for="d in DEPS" :key="d.key" class="dep" :class="{ bad: health && health[d.key] !== 'ok' }">
          <div class="dep-top">
            <span class="dep-name">{{ d.label }}</span>
            <el-tag size="small" :type="health?.[d.key] === 'ok' ? 'success' : 'danger'">
              {{ health?.[d.key] === 'ok' ? '正常' : '异常' }}
            </el-tag>
          </div>
          <div class="dep-note">{{ d.note }}</div>
        </div>
      </div>
      <div class="hint">
        健康检查结果有 3 秒缓存 —— 短时间内连点不会反复打外部依赖。
      </div>
    </el-card>

    <el-card v-loading="vectorLoading">
      <template #header>
        <div class="card-head">
          <span>向量库</span>
          <div class="head-actions">
            <!-- 只在真有孤儿时出现：没有条目时这个操作本身没有意义，
                 而它是**不可逆的真删**，少一个可点的地方就少一次手滑机会 -->
            <el-button
              v-if="vectorHealth && vectorHealth.orphan_vector_count"
              size="small"
              type="danger"
              plain
              :loading="purging"
              @click="purgeOrphans"
            >
              清理孤儿向量（{{ vectorHealth.orphan_vector_count }}）
            </el-button>
            <el-button size="small" :loading="vectorLoading" @click="loadVector">自检</el-button>
          </div>
        </div>
      </template>
      <template v-if="vectorHealth">
        <div v-if="!vectorHealth.available" class="down">
          <el-tag type="danger" size="small">不可用</el-tag>
          <span>{{ vectorHealth.reason }}</span>
        </div>
        <template v-else>
          <!-- 结论先行 + "读不到 ≠ 0"：与「知识库」页那张卡片共用 vectorHealth.js 的判断，
               两处口径必须一致，否则同一个库在两个页面上会给出相反的建议。 -->
          <div class="vector-verdict">
            <el-tag :type="visibilityView(vectorHealth.visibility).type" size="small">
              {{ visibilityView(vectorHealth.visibility).label }}
            </el-tag>
            <span v-if="vectorHealth.visibility_hint">{{ vectorHealth.visibility_hint }}</span>
          </div>
          <!-- 第二条召回路单独报：Milvus 正常不代表关键词路正常（两张卡共用一个判断）。 -->
          <div class="vector-verdict">
            <el-tag :type="keywordPathView(vectorHealth.keyword_path).type" size="small">
              {{ keywordPathView(vectorHealth.keyword_path).label }}
            </el-tag>
            <span v-if="vectorHealth.keyword_path_hint">{{ vectorHealth.keyword_path_hint }}</span>
          </div>
          <div class="vector-grid">
            <div class="vector-item">
              <span class="vnum">{{ metricOrDash(vectorHealth.vector_count) }}</span>
              <span class="vlabel">向量总数（检索可见）</span>
            </div>
            <div class="vector-item">
              <span class="vnum">{{ metricOrDash(vectorHealth.stored_rows) }}</span>
              <span class="vlabel">服务端行数</span>
            </div>
            <div class="vector-item" :class="{ warn: vectorHealth.orphan_vector_count }">
              <span class="vnum">{{ metricOrDash(vectorHealth.orphan_vector_count) }}</span>
              <span class="vlabel">孤儿向量</span>
            </div>
            <div class="vector-item" :class="{ warn: vectorHealth.documents_without_vectors }">
              <span class="vnum">
                {{ metricOrDash(vectorHealth.documents_without_vectors) }}
              </span>
              <span class="vlabel">缺向量文档</span>
            </div>
          </div>
          <div class="hint">
            Milvus {{ vectorHealth.server_version }} · collection
            <code>{{ vectorHealth.collection }}</code>
            <template v-if="!vectorHealth.collection_exists">（尚未创建）</template>
            <br>
            孤儿向量 = 所属知识库已删、却还留在 Milvus 里的向量：会被检索命中、白占
            top_k 名额却取不到正文。有条目时上方会出现「清理孤儿向量」（真删数据、不可逆）。
            <template v-if="vectorHealth.foreign_collections?.length">
              <br>
              同实例其它集合（结构非本应用，不参与检索）：<code>{{ vectorHealth.foreign_collections.join('、') }}</code>
            </template>
          </div>
        </template>
      </template>
      <el-empty v-else description="尚未自检" :image-size="60" />
    </el-card>

    <el-card v-loading="jobsLoading">
      <template #header>
        <div class="card-head">
          <span>
            后台任务队列
            <el-tag size="small" type="info" class="head-tag">排队 {{ jobCounts.queued || 0 }}</el-tag>
            <el-tag size="small" type="warning" class="head-tag">执行中 {{ jobCounts.running || 0 }}</el-tag>
            <el-tag size="small" type="success" class="head-tag">成功 {{ jobCounts.succeeded || 0 }}</el-tag>
            <el-tag size="small" type="danger" class="head-tag">失败 {{ jobCounts.failed || 0 }}</el-tag>
          </span>
          <div class="head-actions">
            <el-select
              v-model="jobStatusFilter"
              placeholder="全部状态"
              clearable
              size="small"
              style="width: 120px"
              @change="loadJobs"
            >
              <el-option v-for="(label, val) in JOB_STATUS_TEXT" :key="val" :label="label" :value="val" />
            </el-select>
            <el-button size="small" :loading="jobsLoading" @click="loadJobs">刷新</el-button>
          </div>
        </div>
      </template>
      <el-empty v-if="!jobs.length" description="暂无后台摄取/向量化任务" :image-size="60" />
      <el-table v-else :data="jobs" size="small">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column label="类型" width="120">
          <template #default="{ row }">{{ JOB_TYPE_TEXT[row.job_type] || row.job_type }}</template>
        </el-table-column>
        <el-table-column label="对象" width="130">
          <template #default="{ row }">
            库 #{{ row.knowledge_base_id }}<template v-if="row.document_id"> · 文档 #{{ row.document_id }}</template>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="JOB_STATUS_TYPE[row.status] || 'info'">
              {{ JOB_STATUS_TEXT[row.status] || row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="阶段 / 进度" width="150">
          <template #default="{ row }">{{ row.stage }} ({{ row.progress }}%)</template>
        </el-table-column>
        <el-table-column label="失败原因" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error_msg || '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.status === 'failed'"
              link
              type="primary"
              size="small"
              @click="retryJobRow(row)"
            >重试</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card v-loading="auditLoading">
      <template #header>
        <div class="card-head">
          <span>最近管理动作</span>
          <div class="head-actions">
            <el-select
              v-model="auditAction"
              placeholder="全部动作"
              clearable
              size="small"
              style="width: 150px"
              @change="loadAudit"
            >
              <el-option v-for="a in auditActions" :key="a.action" :label="a.text" :value="a.action" />
            </el-select>
            <el-button size="small" :loading="auditLoading" @click="loadAudit">刷新</el-button>
          </div>
        </div>
      </template>
      <el-empty
        v-if="!auditLogs.length"
        description="还没有管理动作（改角色 / 授权 / 改可见性 / 建库 / 删库会记在这里）"
        :image-size="60"
      />
      <template v-else>
        <el-table :data="auditLogs" size="small">
          <el-table-column label="时间" width="150">
            <template #default="{ row }">
              {{ (row.created_at || '').replace('T', ' ').slice(0, 16) }}
            </template>
          </el-table-column>
          <el-table-column prop="actor_name" label="操作者" width="120" />
          <el-table-column prop="action_text" label="动作" width="110" />
          <el-table-column label="对象" width="150">
            <template #default="{ row }">
              {{ row.target_name || row.target_id }}
            </template>
          </el-table-column>
          <el-table-column label="详情" min-width="220">
            <template #default="{ row }">
              {{ detailText(row) }}
            </template>
          </el-table-column>
        </el-table>
        <div v-if="auditHasMore" class="more-wrap">
          <el-button size="small" :loading="auditLoading" @click="loadMoreAudit">加载更早的记录</el-button>
        </div>
      </template>
      <div class="hint">
        审计**永不清理** —— 它是"谁改了权限"的唯一凭据，价值随时间增长。
        （`agent_logs` 是运行数据、有过期策略；这张表刻意没有。）
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.sys {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.more-wrap {
  margin-top: 10px;
  text-align: center;
}
.head-tag {
  margin-left: 8px;
}
.deps {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
}
.dep {
  padding: 12px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
}
.dep.bad {
  border-color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}
.dep-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.dep-name {
  font-weight: 600;
}
.dep-note {
  margin-top: 4px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.vector-verdict {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.vector-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
}
.vector-item {
  padding: 10px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
  text-align: center;
}
.vector-item.warn {
  border-color: var(--el-color-warning);
  background: var(--el-color-warning-light-9);
}
.vnum {
  display: block;
  font-size: 20px;
  font-weight: 600;
}
.vector-item.warn .vnum {
  color: var(--el-color-warning);
}
.vlabel {
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.down {
  display: flex;
  align-items: center;
  gap: 8px;
}
.hint {
  margin-top: 10px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
  line-height: 1.7;
}
</style>
