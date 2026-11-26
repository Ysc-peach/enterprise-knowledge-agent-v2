<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowDown,
  ChatDotRound,
  Expand,
  Fold,
  Lock,
  Reading,
  SwitchButton,
} from '@element-plus/icons-vue'

import { authApi } from '../api'
import { useUserStore } from '../stores/user'
import { NAV_ITEMS } from '../router/nav'

const route = useRoute()
const router = useRouter()
const user = useUserStore()

// ---- 侧边栏折叠态持久化 ----
const COLLAPSE_KEY = 'ekb_sidebar_collapsed'
const collapsed = ref(localStorage.getItem(COLLAPSE_KEY) === '1')

function toggleCollapse() {
  collapsed.value = !collapsed.value
  localStorage.setItem(COLLAPSE_KEY, collapsed.value ? '1' : '0')
}

// 导航按「工作台 / 管理与运营」分组，层次清晰
const workspaceItems = computed(() =>
  NAV_ITEMS.filter((i) => i.group !== 'admin' && (!i.admin || user.isAdmin))
)
const adminItems = computed(() =>
  user.isAdmin ? NAV_ITEMS.filter((i) => i.group === 'admin') : []
)

// 应急调试台默认隐藏：仅管理员在 URL 带 ?debug=1 时按需出现，平时界面保持纯净
const showDevtools = computed(
  () =>
    user.isAdmin &&
    (new URLSearchParams(location.search).get('debug') === '1' || route.query.debug === '1')
)
const devtoolsUrl = import.meta.env.DEV ? 'http://127.0.0.1:8000/devtools/' : '/devtools/'

const avatarInitial = computed(() => {
  const name = (user.displayName || 'U').trim()
  return name.slice(0, 1).toUpperCase()
})

// ---- 自助修改密码 ----
const pwdVisible = ref(false)
const pwdSubmitting = ref(false)
const pwdForm = reactive({ old_password: '', new_password: '', confirm_password: '' })

function openChangePassword() {
  pwdForm.old_password = ''
  pwdForm.new_password = ''
  pwdForm.confirm_password = ''
  pwdVisible.value = true
}

async function submitChangePassword() {
  if (!pwdForm.old_password || !pwdForm.new_password) {
    ElMessage.warning('请填写当前密码与新密码')
    return
  }
  if (pwdForm.new_password.length < 6) {
    ElMessage.warning('新密码至少 6 位')
    return
  }
  if (pwdForm.new_password !== pwdForm.confirm_password) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  pwdSubmitting.value = true
  try {
    const body = await authApi.changePassword({
      old_password: pwdForm.old_password,
      new_password: pwdForm.new_password,
    })
    if (body.data?.access_token) {
      user.setAccessToken(body.data.access_token)
    }
    pwdVisible.value = false
    ElMessage.success(body.message || '密码已修改，其他设备登录态已失效')
  } catch {
    /* 拦截器已提示 */
  } finally {
    pwdSubmitting.value = false
  }
}

onMounted(async () => {
  if (user.isLoggedIn && !user.profile) {
    try {
      await user.fetchMe()
    } catch {
      /* 已由拦截器提示 */
    }
  }
})

async function handleLogout() {
  try {
    await ElMessageBox.confirm('确定退出登录？', '提示', { type: 'warning' })
  } catch {
    return
  }
  user.logout()
  router.replace('/login')
}

function handleUserCommand(cmd) {
  if (cmd === 'password') openChangePassword()
  else if (cmd === 'logout') handleLogout()
}
</script>

<template>
  <el-container class="layout">
    <el-aside :width="collapsed ? '68px' : '228px'" class="aside" :class="{ collapsed }">
      <!-- 品牌标识区 -->
      <div class="brand" @click="router.push('/dashboard')">
        <div class="brand-logo"><el-icon><Reading /></el-icon></div>
        <transition name="fade">
          <div v-if="!collapsed" class="brand-text">
            <div class="brand-title">企业知识库</div>
            <div class="brand-sub">Enterprise AI Agent</div>
          </div>
        </transition>
      </div>

      <!-- 分组导航菜单 -->
      <div class="nav-scroll">
        <div v-if="!collapsed" class="nav-group-label">工作台</div>
        <el-menu
          :default-active="route.path"
          :collapse="collapsed"
          :collapse-transition="false"
          router
          class="menu"
        >
          <el-menu-item v-for="item in workspaceItems" :key="item.path" :index="item.path">
            <el-icon><component :is="item.icon" /></el-icon>
            <template #title>{{ item.title }}</template>
          </el-menu-item>
        </el-menu>

        <template v-if="adminItems.length">
          <div v-if="!collapsed" class="nav-group-label admin-label">管理与运营</div>
          <div v-else class="nav-divider" />
          <el-menu
            :default-active="route.path"
            :collapse="collapsed"
            :collapse-transition="false"
            router
            class="menu"
          >
            <el-menu-item v-for="item in adminItems" :key="item.path" :index="item.path">
              <el-icon><component :is="item.icon" /></el-icon>
              <template #title>{{ item.title }}</template>
            </el-menu-item>
          </el-menu>
        </template>
      </div>

      <!-- 侧边栏底部：折叠开关 + 按需应急入口 -->
      <div class="aside-foot">
        <a v-if="showDevtools && !collapsed" :href="devtoolsUrl" target="_blank" rel="noopener" class="devtools-link">
          应急调试台 →
        </a>
        <button type="button" class="collapse-btn" :title="collapsed ? '展开侧栏' : '收起侧栏'" @click="toggleCollapse">
          <el-icon><Expand v-if="collapsed" /><Fold v-else /></el-icon>
          <span v-if="!collapsed">收起侧栏</span>
        </button>
      </div>
    </el-aside>

    <el-container class="content-shell">
      <el-header height="58px" class="header">
        <div class="header-left">
          <div class="header-title">{{ route.meta.title }}</div>
        </div>

        <div class="header-right">
          <!-- 快捷提问入口：不在问答页时一键直达 -->
          <el-button
            v-if="route.path !== '/chat'"
            type="primary"
            size="small"
            class="quick-ask-btn"
            @click="router.push('/chat')"
          >
            <el-icon style="margin-right: 4px"><ChatDotRound /></el-icon>
            发起提问
          </el-button>

          <!-- 头像下拉菜单：收纳角色、改密码、退出 -->
          <el-dropdown trigger="click" placement="bottom-end" @command="handleUserCommand">
            <div class="user-trigger">
              <div class="avatar">{{ avatarInitial }}</div>
              <div class="user-meta">
                <span class="username">{{ user.displayName }}</span>
                <span v-if="user.roleName" class="role-pill" :class="{ admin: user.isAdmin }">
                  {{ user.roleName }}
                </span>
              </div>
              <el-icon class="caret"><ArrowDown /></el-icon>
            </div>
            <template #dropdown>
              <el-dropdown-menu class="user-dropdown">
                <div class="dropdown-profile">
                  <div class="dropdown-name">{{ user.displayName }}</div>
                  <div class="dropdown-role">{{ user.roleName || '已登录用户' }}</div>
                </div>
                <el-dropdown-item command="password" divided>
                  <el-icon><Lock /></el-icon>
                  修改密码
                </el-dropdown-item>
                <el-dropdown-item command="logout" class="danger-item">
                  <el-icon><SwitchButton /></el-icon>
                  退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </el-header>

      <el-main class="main">
        <router-view v-slot="{ Component }">
          <component :is="Component" />
        </router-view>
      </el-main>
    </el-container>

    <!-- 自助修改密码弹窗 -->
    <el-dialog v-model="pwdVisible" title="修改密码" width="420px" :close-on-click-modal="false">
      <el-form label-width="88px">
        <el-form-item label="当前密码">
          <el-input v-model="pwdForm.old_password" type="password" show-password autocomplete="current-password" />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="pwdForm.new_password" type="password" show-password autocomplete="new-password" placeholder="至少 6 位" />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input
            v-model="pwdForm.confirm_password"
            type="password"
            show-password
            autocomplete="new-password"
            @keyup.enter="submitChangePassword"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" :loading="pwdSubmitting" @click="submitChangePassword">确认修改</el-button>
      </template>
    </el-dialog>
  </el-container>
</template>

<style scoped>
.layout {
  height: 100%;
  overflow: hidden;
  background: var(--el-bg-color-page);
}

.content-shell {
  min-width: 0;
  overflow: hidden;
}

/* ---- 侧边栏 ---- */
.aside {
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--el-border-color-lighter);
  background: #ffffff;
  transition: width 0.2s cubic-bezier(0.4, 0, 0.2, 1);
  overflow: hidden;
  user-select: none;
}

.brand {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 16px 16px 14px;
  cursor: pointer;
  flex: none;
}

.aside.collapsed .brand {
  justify-content: center;
  padding: 16px 0 14px;
}

.brand-logo {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: 10px;
  background: linear-gradient(135deg, #4f46e5 0%, #6366f1 100%);
  color: #ffffff;
  font-size: 19px;
  box-shadow: 0 4px 10px rgba(79, 70, 229, 0.28);
}

.brand-text {
  min-width: 0;
  white-space: nowrap;
}

.brand-title {
  font-size: 15.5px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: var(--el-text-color-primary);
  line-height: 1.2;
}

.brand-sub {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
  letter-spacing: 0.02em;
}

/* ---- 分组菜单 ---- */
.nav-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 6px 0 12px;
}

.nav-group-label {
  padding: 10px 18px 6px;
  font-size: 11px;
  font-weight: 600;
  color: #9ca3af;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

.nav-group-label.admin-label {
  margin-top: 10px;
}

.nav-divider {
  height: 1px;
  background: var(--el-border-color-lighter);
  margin: 10px 16px;
}

.menu {
  border-right: none !important;
  background: transparent !important;
}

.menu :deep(.el-menu-item) {
  height: 40px;
  line-height: 40px;
  margin: 2px 10px;
  padding: 0 12px !important;
  border-radius: 8px;
  color: #4b5563;
  font-size: 13.5px;
  font-weight: 500;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.aside.collapsed .menu :deep(.el-menu-item) {
  margin: 4px 10px;
  padding: 0 !important;
  justify-content: center;
}

.menu :deep(.el-menu-item:hover) {
  background: #f3f4f8;
  color: var(--el-text-color-primary);
}

.menu :deep(.el-menu-item.is-active) {
  background: #eef2ff;
  color: #4f46e5;
  font-weight: 600;
}

.menu :deep(.el-menu-item .el-icon) {
  font-size: 17px;
  margin-right: 10px;
}

.aside.collapsed .menu :deep(.el-menu-item .el-icon) {
  margin-right: 0;
}

/* ---- 侧边栏底部 ---- */
.aside-foot {
  padding: 10px 12px;
  border-top: 1px solid var(--el-border-color-lighter);
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex: none;
}

.devtools-link {
  font-size: 12px;
  color: var(--el-color-primary);
  text-decoration: none;
  padding: 4px 8px;
  border-radius: 6px;
}

.devtools-link:hover {
  background: #eef2ff;
}

.collapse-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  height: 34px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #6b7280;
  font-size: 13px;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.collapse-btn:hover {
  background: #f3f4f8;
  color: var(--el-text-color-primary);
}

/* ---- 顶栏 ---- */
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 22px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(8px);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.header-title {
  font-size: 16px;
  font-weight: 650;
  color: var(--el-text-color-primary);
  letter-spacing: -0.01em;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 14px;
}

.quick-ask-btn {
  border-radius: 999px !important;
  padding: 6px 14px !important;
}

.user-trigger {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 4px 10px 4px 5px;
  border-radius: 999px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.user-trigger:hover {
  background: #f3f4f8;
  border-color: var(--el-border-color-lighter);
}

.avatar {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  background: linear-gradient(135deg, #4f46e5 0%, #818cf8 100%);
  color: #ffffff;
  font-size: 13px;
  font-weight: 700;
  display: grid;
  place-items: center;
  flex: none;
}

.user-meta {
  display: flex;
  align-items: center;
  gap: 6px;
}

.username {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--el-text-color-primary);
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.role-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-weight: 500;
}

.role-pill.admin {
  background: #eef2ff;
  color: #4f46e5;
}

.caret {
  font-size: 12px;
  color: #9ca3af;
}

.dropdown-profile {
  padding: 8px 14px 6px;
}

.dropdown-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.dropdown-role {
  font-size: 11.5px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
}

:deep(.danger-item) {
  color: var(--el-color-danger) !important;
}

/* ---- 主内容区 ---- */
.main {
  background: var(--el-bg-color-page);
  padding: 18px 20px;
  min-height: 0;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.15s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
