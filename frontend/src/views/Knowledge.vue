<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import { knowledgeApi, faqApi, vectorApi } from '../api'
import { keywordPathView, metricOrDash, visibilityView } from '../utils/vectorHealth'
import { useUserStore } from '../stores/user'

const router = useRouter()
const user = useUserStore()

const loading = ref(false)
const rows = ref([])

const editVisible = ref(false)
const editing = ref(null) // null = 新建
const form = reactive({ name: '', description: '', is_public: false })
const formRef = ref()
const formRules = {
  name: [
    { required: true, message: '请输入名称', trigger: 'blur' },
    { max: 64, message: '不超过 64 个字符', trigger: 'blur' },
  ],
}

const memberVisible = ref(false)
const memberTab = ref('users')
const memberKb = ref(null)
const members = ref([])
const grantForm = reactive({ user_id: null, permission: 'read' })
const candidates = ref([])
const candidateLoading = ref(false)
const groupGrants = ref([])
const groupCandidates = ref([])
const groupGrantForm = reactive({ group_id: null, permission: 'read' })

// 库级权限：admin 可以改库和管成员，write 可以传文档，read 只能看
function canManage(kb) {
  return user.isAdmin || kb.my_permission === 'admin'
}

const permissionText = { read: '只读', write: '可写', admin: '管理' }
const permissionTagType = { read: 'info', write: 'warning', admin: 'success' }

// ==================== 常见问题（FAQ）====================
// 库级 admin 才能改；配好的 FAQ 会在问答页该库下置顶展示。
const faqVisible = ref(false)
const faqKb = ref(null)
const faqs = ref([])
const faqLoading = ref(false)
const faqDraft = reactive({ question: '', answer: '', aliasesText: '', sort_order: 0 })
const faqEditingId = ref(null)
const FAQ_MAX = 10

async function openFaq(kb) {
  faqKb.value = kb
  resetFaqDraft()
  faqVisible.value = true
  await loadFaqs()
}

function resetFaqDraft() {
  faqEditingId.value = null
  faqDraft.question = ''
  faqDraft.answer = ''
  faqDraft.aliasesText = ''
  faqDraft.sort_order = faqs.value.length
}

function startEditFaq(row) {
  faqEditingId.value = row.id
  faqDraft.question = row.question
  faqDraft.answer = row.answer
  faqDraft.aliasesText = (row.aliases || []).join('\n')
  faqDraft.sort_order = row.sort_order ?? 0
}

async function loadFaqs() {
  if (!faqKb.value) return
  faqLoading.value = true
  try {
    const body = await faqApi.list(faqKb.value.id)
    faqs.value = body.data || []
  } catch {
    faqs.value = []
  } finally {
    faqLoading.value = false
  }
}

async function submitFaq() {
  const q = faqDraft.question.trim()
  const a = faqDraft.answer.trim()
  if (!q || !a) return
  const aliases = (faqDraft.aliasesText || '')
    .split(/[\n,，;；]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  try {
    if (faqEditingId.value != null) {
      await faqApi.update(faqEditingId.value, {
        question: q,
        answer: a,
        aliases,
        sort_order: Number(faqDraft.sort_order) || 0,
      })
      ElMessage.success('已更新')
    } else {
      await faqApi.create({
        knowledge_base_id: faqKb.value.id,
        question: q,
        answer: a,
        aliases: aliases.length ? aliases : null,
        sort_order: Number(faqDraft.sort_order) || faqs.value.length,
      })
      ElMessage.success('已添加')
    }
    await loadFaqs()
    resetFaqDraft()
  } catch {
    /* 拦截器已提示（含"已达 10 条上限"或重复问题） */
  }
}

async function removeFaq(row) {
  try {
    await ElMessageBox.confirm(`删除「${row.question}」？`, '提示', { type: 'warning' })
  } catch {
    return
  }
  try {
    await faqApi.remove(row.id)
    await loadFaqs()
  } catch {
    /* 拦截器已提示 */
  }
}

// ==================== 专有领域词典（V2.1）====================
const lexVisible = ref(false)
const lexKb = ref(null)
const lexText = ref('')
const lexLoading = ref(false)
const lexSaving = ref(false)

async function openLexicon(kb) {
  lexKb.value = kb
  lexText.value = ''
  lexVisible.value = true
  lexLoading.value = true
  try {
    const body = await knowledgeApi.getLexicon(kb.id)
    lexText.value = (body.data?.domain_words || []).join('\n')
  } catch {
    lexText.value = ''
  } finally {
    lexLoading.value = false
  }
}

async function saveLexicon() {
  if (!lexKb.value) return
  const words = lexText.value
    .split(/[\n,，、;；]+/)
    .map((w) => w.trim())
    .filter((w) => w.length >= 2)
  lexSaving.value = true
  try {
    await knowledgeApi.updateLexicon(lexKb.value.id, words)
    ElMessage.success(`专有词典已保存（${words.length} 词）`)
    lexVisible.value = false
    await load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    lexSaving.value = false
  }
}

// ---- 向量库自检 ----
const vectorLoading = ref(false)
const vectorHealth = ref(null)

async function loadVectorHealth() {
  vectorLoading.value = true
  try {
    const body = await vectorApi.health()
    vectorHealth.value = body.data || null
  } catch {
    /* 拦截器已提示（非管理员会看到"无权限"） */
  } finally {
    vectorLoading.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const body = await knowledgeApi.list()
    rows.value = body.data || []
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editing.value = null
  form.name = ''
  form.description = ''
  form.is_public = false
  editVisible.value = true
}

function openEdit(kb) {
  editing.value = kb
  form.name = kb.name
  form.description = kb.description || ''
  form.is_public = !!kb.is_public
  editVisible.value = true
}

async function submitForm() {
  const ok = await formRef.value.validate().catch(() => false)
  if (!ok) return
  const payload = {
    name: form.name.trim(),
    description: form.description?.trim() || null,
    is_public: form.is_public,
  }
  try {
    if (editing.value) {
      await knowledgeApi.update(editing.value.id, payload)
      ElMessage.success('已保存')
    } else {
      await knowledgeApi.create(payload)
      ElMessage.success('已创建')
    }
    editVisible.value = false
    await load()
  } catch {
    /* 拦截器已提示 */
  }
}

async function removeKb(kb) {
  try {
    await ElMessageBox.confirm(
      `删除知识库「${kb.name}」会一并删掉它的文档、切分块、向量和磁盘文件，且不可恢复。确定继续？`,
      '危险操作',
      { type: 'warning', confirmButtonText: '确认删除', confirmButtonClass: 'el-button--danger' }
    )
  } catch {
    return
  }
  try {
    await knowledgeApi.remove(kb.id)
    ElMessage.success('已删除')
    await load()
  } catch {
    /* 拦截器已提示 */
  }
}

async function openMembers(kb) {
  memberKb.value = kb
  memberTab.value = 'users'
  memberVisible.value = true
  grantForm.user_id = null
  grantForm.permission = 'read'
  groupGrantForm.group_id = null
  groupGrantForm.permission = 'read'
  candidates.value = []
  await Promise.all([loadMembers(), loadGroupGrants()])
}

async function loadGroupGrants() {
  if (!memberKb.value) return
  try {
    const [gRes, cRes] = await Promise.all([
      knowledgeApi.groupGrants(memberKb.value.id),
      knowledgeApi.groupCandidates(memberKb.value.id),
    ])
    groupGrants.value = gRes.data || []
    groupCandidates.value = cRes.data || []
  } catch {
    groupGrants.value = []
    groupCandidates.value = []
  }
}

async function grantGroup() {
  if (!groupGrantForm.group_id) {
    ElMessage.warning('请先选择部门/用户组')
    return
  }
  try {
    await knowledgeApi.grantGroup(memberKb.value.id, {
      group_id: groupGrantForm.group_id,
      permission: groupGrantForm.permission,
    })
    ElMessage.success('按组授权成功')
    groupGrantForm.group_id = null
    await loadGroupGrants()
  } catch {
    /* 拦截器已提示 */
  }
}

async function revokeGroup(row) {
  try {
    await ElMessageBox.confirm(`撤销部门/用户组「${row.group_name}」对该知识库的权限？`, '提示', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await knowledgeApi.revokeGroup(memberKb.value.id, row.group_id)
    ElMessage.success('已撤销组授权')
    await loadGroupGrants()
  } catch {
    /* 拦截器已提示 */
  }
}

async function loadMembers() {
  try {
    const body = await knowledgeApi.members(memberKb.value.id)
    members.value = body.data || []
  } catch {
    members.value = []
  }
}

// 库级 admin 用窄端点按用户名找候选（只回 id+username，必须带 keyword）。
// 用 remote 搜索而不是一次性列全站用户：端点本身就不给"列出全部"的能力。
async function loadCandidates(keyword) {
  if (!keyword || !keyword.trim()) {
    candidates.value = []
    return
  }
  candidateLoading.value = true
  try {
    const body = await knowledgeApi.memberCandidates(memberKb.value.id, keyword.trim())
    const exists = new Set(members.value.map((m) => m.user_id))
    candidates.value = (body.data || []).filter(
      (u) => !exists.has(u.id) && u.id !== memberKb.value.owner_id
    )
  } catch {
    candidates.value = []
  } finally {
    candidateLoading.value = false
  }
}

async function grant() {
  if (!grantForm.user_id) {
    ElMessage.warning('请先选择用户')
    return
  }
  try {
    await knowledgeApi.grant(memberKb.value.id, {
      user_id: grantForm.user_id,
      permission: grantForm.permission,
    })
    ElMessage.success('已授权')
    grantForm.user_id = null
    candidates.value = []
    await loadMembers()
  } catch {
    /* 拦截器已提示 */
  }
}

async function revoke(row) {
  try {
    await ElMessageBox.confirm(`移除成员 ${row.username}？`, '提示', { type: 'warning' })
  } catch {
    return
  }
  try {
    await knowledgeApi.revoke(memberKb.value.id, row.user_id)
    ElMessage.success('已移除')
    candidates.value = []
    await loadMembers()
  } catch {
    /* 拦截器已提示 */
  }
}

function goDocuments(kb) {
  router.push({ path: '/documents', query: { kb: kb.id } })
}

function goChat(kb) {
  router.push({ path: '/chat', query: { kb: kb.id } })
}

const isEmpty = computed(() => !loading.value && rows.value.length === 0)

onMounted(load)
</script>

<template>
  <div>
    <!-- 向量库自检：devtools 里唯一有日常运维价值、而前端一直没有的功能。
         孤儿向量 / 向量缺失都会静默改变检索结果，documents 表里却没有对应字段，
         从任何界面上都看不出来 —— 所以给它一个正式入口，而不是埋在应急调试台里。 -->
    <el-card v-if="user.isAdmin" v-loading="vectorLoading" class="vector-card">
      <template #header>
        <div class="card-head">
          <span>向量库自检</span>
          <el-button size="small" :loading="vectorLoading" @click="loadVectorHealth">自检</el-button>
        </div>
      </template>

      <template v-if="vectorHealth">
        <div v-if="!vectorHealth.available" class="vector-down">
          <el-tag type="danger" size="small">不可用</el-tag>
          <span class="vector-reason">{{ vectorHealth.reason }}</span>
        </div>
        <template v-else>
          <!-- 结论先行：四个数字本身看不出"数据在但读不到"这种最坑的状态，
               所以把后端的 visibility 放在数字上面，而不是藏在说明文字里。 -->
          <div class="vector-verdict">
            <el-tag :type="visibilityView(vectorHealth.visibility).type" size="small">
              {{ visibilityView(vectorHealth.visibility).label }}
            </el-tag>
            <span v-if="vectorHealth.visibility_hint" class="vector-hint">
              {{ vectorHealth.visibility_hint }}
            </span>
          </div>
          <!-- 第二条召回路单独报：Milvus 正常不代表关键词路正常。
               2026-10-27 那次就是向量路全绿、FULLTEXT 一条都不回。 -->
          <div class="vector-verdict">
            <el-tag :type="keywordPathView(vectorHealth.keyword_path).type" size="small">
              {{ keywordPathView(vectorHealth.keyword_path).label }}
            </el-tag>
            <span v-if="vectorHealth.keyword_path_hint" class="vector-hint">
              {{ vectorHealth.keyword_path_hint }}
            </span>
          </div>
          <div class="vector-grid">
            <div class="vector-item">
              <span class="vector-num">{{ metricOrDash(vectorHealth.vector_count) }}</span>
              <span class="vector-label">向量总数（检索可见）</span>
            </div>
            <div class="vector-item">
              <span class="vector-num">{{ metricOrDash(vectorHealth.stored_rows) }}</span>
              <span class="vector-label">服务端行数</span>
            </div>
            <div class="vector-item" :class="{ warn: vectorHealth.orphan_vector_count }">
              <span class="vector-num">{{ metricOrDash(vectorHealth.orphan_vector_count) }}</span>
              <span class="vector-label">孤儿向量</span>
            </div>
            <div class="vector-item" :class="{ warn: vectorHealth.documents_without_vectors }">
              <span class="vector-num">
                {{ metricOrDash(vectorHealth.documents_without_vectors) }}
              </span>
              <span class="vector-label">缺向量文档</span>
            </div>
          </div>
          <div class="vector-meta">
            Milvus {{ vectorHealth.server_version }}　·　collection
            <code>{{ vectorHealth.collection }}</code>
            <template v-if="!vectorHealth.collection_exists">（尚未创建）</template>
          </div>
          <!-- 同实例里的陌生集合：它们有行数，但本应用永远读不到。
               不指出来的话，"看到有向量"就会把人引向错误的结论。 -->
          <div v-if="vectorHealth.foreign_collections?.length" class="vector-meta">
            同实例其它集合（非本应用结构，不参与检索）：<code>{{ vectorHealth.foreign_collections.join('、') }}</code>
          </div>
          <div v-if="vectorHealth.orphan_vector_count || vectorHealth.documents_without_vectors" class="vector-warn">
            <template v-if="vectorHealth.orphan_vector_count">
              孤儿向量：所属知识库已删除、却仍留在 Milvus 里 —— 它们会被检索命中，占着 top_k 名额，
              却拿不到正文（答案里出现"内容缺失"就是它）。<br>
            </template>
            <template v-if="vectorHealth.documents_without_vectors">
              缺向量文档：已处理完成却一条向量都没有 —— 它们<b>永远检索不到</b>，答案里也引用不到。
              去「文档管理」对它们点"向量化"即可。
            </template>
          </div>
          <!-- 与"缺向量"处置方式**相反**的一种状态，必须单独说：
               重灌向量只会临时治好它，而且会让人以为数据丢过。 -->
          <div v-if="vectorHealth.visibility === 'not_visible'" class="vector-warn danger">
            <b>不要重新向量化</b>：数据其实在库里，只是检索路径读不到。
            服务端已写入会自动落盘；若仍反复出现，要在 Milvus 侧确认 collection 已 load、
            以及 flush（落盘）是否成功 —— 重启后读不到就是这个原因。
          </div>
        </template>
      </template>
      <div v-else class="vector-empty">点右上角「自检」查看向量库状态</div>
    </el-card>

    <el-card>
      <template #header>
        <div class="card-head">
          <span>知识库</span>
          <div class="head-actions">
            <el-button :loading="loading" @click="load">刷新</el-button>
            <el-button v-if="user.isAdmin" type="primary" @click="openCreate">新建知识库</el-button>
          </div>
        </div>
      </template>

      <el-table v-loading="loading" :data="rows" stripe>
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="name" label="名称" min-width="150" />
        <el-table-column prop="description" label="描述" min-width="200" show-overflow-tooltip />
        <el-table-column label="文档数" width="84" align="center">
          <template #default="{ row }">{{ row.document_count ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="可见性" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_public ? 'success' : 'info'">
              {{ row.is_public ? '公开' : '私有' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="我的权限" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="permissionTagType[row.my_permission] || 'info'">
              {{ permissionText[row.my_permission] || row.my_permission }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建者" width="120">
          <template #default="{ row }">{{ row.owner?.username || row.owner_id }}</template>
        </el-table-column>
        <el-table-column label="操作" width="350" fixed="right">
          <template #default="{ row }">
            <el-button link type="success" @click="goChat(row)">去提问</el-button>
            <el-button link type="primary" @click="goDocuments(row)">文档</el-button>
            <!-- 「成员」给库级 admin：后端成员端点本就按库级 admin 鉴权，
                 选人下拉走窄端点 member-candidates，不再依赖 require_admin 的 /api/users。 -->
            <el-button v-if="canManage(row)" link type="primary" @click="openMembers(row)">成员</el-button>
            <el-button v-if="canManage(row)" link type="primary" @click="openFaq(row)">常见问题</el-button>
            <el-button v-if="canManage(row)" link type="primary" @click="openLexicon(row)">词典</el-button>
            <el-button v-if="canManage(row)" link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button v-if="user.isAdmin" link type="danger" @click="removeKb(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-if="isEmpty" description="还没有知识库">
        <el-button v-if="user.isAdmin" type="primary" @click="openCreate">新建一个</el-button>
        <span v-else class="hint">请联系管理员为你授权</span>
      </el-empty>
    </el-card>

    <!-- 常见问题（FAQ）。配好的条目会在问答页这个库下置顶 ——
         高频问题不用每次都调模型，也顺带统一了口径。 -->
    <el-dialog
      v-model="faqVisible"
      :title="faqKb ? `常见问题 · ${faqKb.name}` : '常见问题'"
      width="640px"
    >
      <div class="faq-tip">
        最多 {{ FAQ_MAX }} 条（{{ faqs.length }}/{{ FAQ_MAX }}）。答案<b>不参与检索</b> ——
        它是命中即返回的快捷方式，与 RAG 两条独立的路。
      </div>

      <el-table v-loading="faqLoading" :data="faqs" size="small" max-height="320">
        <el-table-column prop="sort_order" label="排序" width="60" />
        <el-table-column prop="question" label="问题" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.question }}</span>
            <el-tag v-if="row.aliases?.length" size="small" type="info" style="margin-left: 6px">
              +{{ row.aliases.length }} 同义问法
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="answer" label="标准答案" min-width="210" show-overflow-tooltip />
        <el-table-column label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="startEditFaq(row)">编辑</el-button>
            <el-button link type="danger" @click="removeFaq(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <span class="hint">还没有配置常见问题</span>
        </template>
      </el-table>

      <div class="faq-add">
        <div class="faq-row">
          <el-input
            v-model="faqDraft.question"
            placeholder="问题，如：年假可以休几天"
            maxlength="200"
            style="flex: 1"
          />
          <el-input-number
            v-model="faqDraft.sort_order"
            :min="0"
            :max="999"
            size="small"
            controls-position="right"
            style="width: 96px"
            title="排序值（越小越靠前）"
          />
        </div>
        <el-input
          v-model="faqDraft.aliasesText"
          type="textarea"
          :rows="2"
          placeholder="可选同义问法（逗号或换行分隔，均参与归一化精准匹配，如：年假天数、带薪年假怎么算）"
        />
        <el-input
          v-model="faqDraft.answer"
          type="textarea"
          :rows="2"
          maxlength="2000"
          placeholder="标准答案"
        />
        <div class="faq-actions">
          <el-button v-if="faqEditingId != null" @click="resetFaqDraft">取消编辑</el-button>
          <el-button
            type="primary"
            :disabled="!faqDraft.question.trim() || !faqDraft.answer.trim() || (faqEditingId == null && faqs.length >= FAQ_MAX)"
            @click="submitFaq"
          >{{ faqEditingId != null ? '保存修改' : '添加' }}</el-button>
        </div>
      </div>
      <template #footer>
        <el-button @click="faqVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 专有领域词典弹窗（V2.1） -->
    <el-dialog
      v-model="lexVisible"
      :title="lexKb ? `专有领域词典 · ${lexKb.name}` : '专有领域词典'"
      width="520px"
    >
      <div class="faq-tip">
        输入本知识库特有的业务术语、设备型号或内部缩写（每行一个或逗号分隔，最多 500 词）。
        保存后实时热加载进分词器，提升关键词路精准召回。
      </div>
      <el-input
        v-model="lexText"
        v-loading="lexLoading"
        type="textarea"
        :rows="8"
        placeholder="例如：&#10;ISO27001&#10;CNC-3000&#10;年终述职&#10;差旅补贴"
      />
      <template #footer>
        <el-button @click="lexVisible = false">取消</el-button>
        <el-button type="primary" :loading="lexSaving" @click="saveLexicon">保存词典</el-button>
      </template>
    </el-dialog>

    <!-- 新建 / 编辑 -->
    <el-dialog v-model="editVisible" :title="editing ? '编辑知识库' : '新建知识库'" width="480px">
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="80px">
        <el-form-item label="名称" prop="name">
          <el-input v-model="form.name" placeholder="例如：员工手册" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="3" placeholder="可选" />
        </el-form-item>
        <el-form-item label="公开">
          <el-switch v-model="form.is_public" />
          <span class="form-hint">公开后所有登录用户都能检索到它</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" @click="submitForm">确定</el-button>
      </template>
    </el-dialog>

    <!-- 成员与部门/用户组授权 -->
    <el-drawer v-model="memberVisible" :title="`权限管理 · ${memberKb?.name || ''}`" size="560px">
      <div v-if="memberKb" class="owner-line">
        创建者：<b>{{ memberKb.owner?.username || memberKb.owner_id }}</b>（默认拥有全部权限）
      </div>

      <el-tabs v-model="memberTab">
        <el-tab-pane label="按个人授权" name="users">
          <el-table :data="members" size="small" stripe>
            <el-table-column prop="username" label="用户" min-width="120" />
            <el-table-column label="权限" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="permissionTagType[row.permission] || 'info'">
                  {{ permissionText[row.permission] || row.permission }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="80">
              <template #default="{ row }">
                <el-button link type="danger" @click="revoke(row)">移除</el-button>
              </template>
            </el-table-column>
          </el-table>

          <el-divider>添加个人成员</el-divider>

          <div class="grant-row">
            <el-select
              v-model="grantForm.user_id"
              placeholder="输入用户名搜索"
              filterable
              remote
              clearable
              :remote-method="loadCandidates"
              :loading="candidateLoading"
              style="flex: 1"
            >
              <el-option v-for="u in candidates" :key="u.id" :label="`${u.username}（id=${u.id}）`" :value="u.id" />
            </el-select>
            <el-select v-model="grantForm.permission" style="width: 110px">
              <el-option label="只读" value="read" />
              <el-option label="可写" value="write" />
              <el-option label="管理" value="admin" />
            </el-select>
            <el-button type="primary" @click="grant">授权</el-button>
          </div>
        </el-tab-pane>

        <el-tab-pane :label="`按部门/用户组授权 (${groupGrants.length})`" name="groups">
          <el-table :data="groupGrants" size="small" stripe>
            <el-table-column prop="group_name" label="部门/用户组" min-width="130" />
            <el-table-column prop="group_code" label="编码" width="110">
              <template #default="{ row }"><code>{{ row.group_code }}</code></template>
            </el-table-column>
            <el-table-column label="权限" width="85">
              <template #default="{ row }">
                <el-tag size="small" :type="permissionTagType[row.permission] || 'info'">
                  {{ permissionText[row.permission] || row.permission }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="75">
              <template #default="{ row }">
                <el-button link type="danger" @click="revokeGroup(row)">撤销</el-button>
              </template>
            </el-table-column>
            <template #empty>
              <span class="hint">尚未给任何部门/用户组授权</span>
            </template>
          </el-table>

          <el-divider>按部门/用户组批量授权</el-divider>

          <div class="grant-row">
            <el-select
              v-model="groupGrantForm.group_id"
              placeholder="选择部门/用户组"
              filterable
              clearable
              style="flex: 1"
            >
              <el-option
                v-for="g in groupCandidates"
                :key="g.id"
                :label="`${g.name} (${g.code} · ${g.member_count}人)`"
                :value="g.id"
              />
            </el-select>
            <el-select v-model="groupGrantForm.permission" style="width: 110px">
              <el-option label="只读" value="read" />
              <el-option label="可写" value="write" />
              <el-option label="管理" value="admin" />
            </el-select>
            <el-button type="primary" @click="grantGroup">授权</el-button>
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-drawer>
  </div>
</template>

<style scoped>
.hint {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.form-hint {
  margin-left: 10px;
  color: var(--el-text-color-secondary);
  font-size: var(--el-font-size-extra-small);
}

/* ---- 常见问题 ---- */
.faq-tip {
  margin-bottom: 10px;
  font-size: var(--el-font-size-extra-small);
  line-height: 1.7;
  color: var(--el-text-color-secondary);
}

.faq-add {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 12px;
}
.faq-row {
  display: flex;
  gap: 8px;
  align-items: center;
}
.faq-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.owner-line {
  margin-bottom: 10px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.grant-row {
  display: flex;
  gap: 8px;
}

/* ---- 向量库自检卡片 ---- */
.vector-card {
  margin-bottom: 14px;
}
/* 结论行：标签 + 后端给的人话。放在四个数字**上面** ——
   "数据在但读不到"这种状态，光看数字是看不出来的。 */
.vector-verdict {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.vector-hint {
  font-size: 12px;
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
.vector-num {
  display: block;
  font-size: 20px;
  font-weight: 600;
  line-height: 1.3;
}
.vector-item.warn .vector-num {
  color: var(--el-color-warning);
}
.vector-label {
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.vector-meta {
  margin-top: 10px;
  font-size: var(--el-font-size-extra-small);
  color: var(--el-text-color-secondary);
}
.vector-warn {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--el-color-warning-light-9);
  color: var(--el-text-color-regular);
  font-size: var(--el-font-size-extra-small);
  line-height: 1.7;
}
/* 同一块版式、不同严重度：not_visible 是"数据在但读不到"，比"缺向量"更需要拦住人别去重灌 */
.vector-warn.danger {
  background: var(--el-color-danger-light-9);
}
.vector-down {
  display: flex;
  align-items: center;
  gap: 8px;
}
.vector-reason {
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.vector-empty {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
</style>
