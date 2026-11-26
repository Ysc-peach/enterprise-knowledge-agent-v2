<script setup>
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  DocumentChecked,
  Key,
  Lock,
  MagicStick,
  Message,
  Reading,
  User,
} from '@element-plus/icons-vue'

import { authApi } from '../api'
import { useUserStore } from '../stores/user'

const router = useRouter()
const user = useUserStore()

const tab = ref('login')
const loading = ref(false)
const loginFormRef = ref()
const regFormRef = ref()

// 自助注册默认关（企业内部账号由管理员开通），先按 false 渲染避免闪烁
const allowRegister = ref(false)

const FEATURES = [
  {
    icon: DocumentChecked,
    title: '严守原文与章节溯源',
    desc: '支持 PDF / Word / Excel 父子分层索引，每条回答带可核对的 [n] 原文引用',
  },
  {
    icon: Key,
    title: '检索期权限强隔离',
    desc: '部门 / 用户组与个人权限合并控制，撤权后历史回放与检索同步生效',
  },
  {
    icon: MagicStick,
    title: '问答质量与运营飞轮',
    desc: 'FAQ 归一化秒级拦截、多步 Agent 流式输出、Bad Case 一键沉淀与成本可观测',
  },
]

onMounted(async () => {
  try {
    const body = await authApi.config()
    allowRegister.value = !!body.data?.allow_register
  } catch {
    // 登录页不因配置接口失败阻塞
  }
})

const loginForm = reactive({ username: '', password: '' })
const regForm = reactive({ username: '', email: '', password: '', confirm: '' })

const loginRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

const regRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { min: 3, max: 64, message: '3-64 位', trigger: 'blur' },
    { pattern: /^[A-Za-z0-9_]+$/, message: '只能是字母、数字、下划线', trigger: 'blur' },
  ],
  email: [
    { required: true, message: '请输入邮箱', trigger: 'blur' },
    { type: 'email', message: '邮箱格式不正确', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    { min: 6, max: 72, message: '6-72 位', trigger: 'blur' },
  ],
  confirm: [
    {
      validator: (_rule, value, cb) => {
        if (!value) return cb(new Error('请再次输入密码'))
        if (value !== regForm.password) return cb(new Error('两次输入的密码不一致'))
        cb()
      },
      trigger: 'blur',
    },
  ],
}

async function doLogin() {
  const ok = await loginFormRef.value.validate().catch(() => false)
  if (!ok) return
  loading.value = true
  try {
    await user.login(loginForm.username, loginForm.password)
    ElMessage.success('登录成功')
    router.replace('/')
  } catch {
    /* 错误提示已由 http 拦截器统一给出 */
  } finally {
    loading.value = false
  }
}

async function doRegister() {
  const ok = await regFormRef.value.validate().catch(() => false)
  if (!ok) return
  loading.value = true
  try {
    await user.register({
      username: regForm.username,
      email: regForm.email,
      password: regForm.password,
    })
    ElMessage.success('注册成功，请使用新账号登录')
    loginForm.username = regForm.username
    loginForm.password = ''
    tab.value = 'login'
  } catch {
    /* 同上 */
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="bg-orb orb-1" />
    <div class="bg-orb orb-2" />

    <div class="login-shell">
      <!-- 左侧：企业 AI 品牌展示区 -->
      <section class="brand-panel">
        <div class="brand-glow" />
        <div class="brand-top">
          <div class="brand-badge">
            <span class="badge-icon"><el-icon><Reading /></el-icon></span>
            <span class="badge-text">企业知识库智能 Agent</span>
          </div>

          <h1 class="hero-title">
            让每一份企业文档，<br>都成为可核对的智能回答
          </h1>
          <p class="hero-sub">
            面向企业内部制度、技术规范与业务手册的私有化 RAG + Agent 知识中枢。
          </p>

          <div class="feature-list">
            <div v-for="f in FEATURES" :key="f.title" class="feature-item">
              <div class="feature-icon">
                <el-icon><component :is="f.icon" /></el-icon>
              </div>
              <div>
                <div class="feature-title">{{ f.title }}</div>
                <div class="feature-desc">{{ f.desc }}</div>
              </div>
            </div>
          </div>
        </div>

        <div class="brand-foot">
          <span>Enterprise Knowledge Base · V2.2</span>
          <span>私有部署 · 权限隔离 · 全链路可溯源</span>
        </div>
      </section>

      <!-- 右侧：洁净登录 / 注册面板 -->
      <section class="form-panel">
        <div class="form-wrap">
          <div class="mobile-brand">
            <span class="mobile-logo"><el-icon><Reading /></el-icon></span>
            <span>企业知识库智能 Agent</span>
          </div>

          <div class="form-head">
            <h2 class="form-title">{{ tab === 'register' ? '创建新账号' : '欢迎回来' }}</h2>
            <p class="form-sub">
              {{
                tab === 'register'
                  ? '填写信息完成注册，注册后请使用账号登录'
                  : '请输入您的企业账号与密码进入工作台'
              }}
            </p>
          </div>

          <!-- 仅当开放自助注册时渲染简洁胶囊切换器；默认关闭时不出现多余的单个 Tab 线 -->
          <div v-if="allowRegister" class="mode-switch">
            <button
              type="button"
              class="switch-btn"
              :class="{ active: tab === 'login' }"
              @click="tab = 'login'"
            >
              账号登录
            </button>
            <button
              type="button"
              class="switch-btn"
              :class="{ active: tab === 'register' }"
              @click="tab = 'register'"
            >
              自助注册
            </button>
          </div>

          <el-form
            v-if="tab === 'login'"
            ref="loginFormRef"
            :model="loginForm"
            :rules="loginRules"
            label-position="top"
            class="auth-form"
            @submit.prevent="doLogin"
          >
            <el-form-item label="用户名" prop="username">
              <el-input
                v-model="loginForm.username"
                placeholder="请输入用户名"
                size="large"
                clearable
                autocomplete="username"
                :prefix-icon="User"
              />
            </el-form-item>
            <el-form-item label="密码" prop="password">
              <el-input
                v-model="loginForm.password"
                type="password"
                placeholder="请输入密码"
                size="large"
                show-password
                autocomplete="current-password"
                :prefix-icon="Lock"
                @keyup.enter="doLogin"
              />
            </el-form-item>
            <el-button
              type="primary"
              size="large"
              class="submit-btn"
              :loading="loading"
              @click="doLogin"
            >
              登录工作台
            </el-button>
          </el-form>

          <el-form
            v-else
            ref="regFormRef"
            :model="regForm"
            :rules="regRules"
            label-position="top"
            class="auth-form"
            @submit.prevent="doRegister"
          >
            <el-form-item label="用户名" prop="username">
              <el-input
                v-model="regForm.username"
                placeholder="3-64 位字母、数字或下划线"
                size="large"
                clearable
                :prefix-icon="User"
              />
            </el-form-item>
            <el-form-item label="企业邮箱" prop="email">
              <el-input
                v-model="regForm.email"
                placeholder="name@company.com"
                size="large"
                clearable
                :prefix-icon="Message"
              />
            </el-form-item>
            <el-form-item label="密码" prop="password">
              <el-input
                v-model="regForm.password"
                type="password"
                placeholder="至少 6 位密码"
                size="large"
                show-password
                :prefix-icon="Lock"
              />
            </el-form-item>
            <el-form-item label="确认密码" prop="confirm">
              <el-input
                v-model="regForm.confirm"
                type="password"
                placeholder="请再次输入密码"
                size="large"
                show-password
                :prefix-icon="Lock"
                @keyup.enter="doRegister"
              />
            </el-form-item>
            <el-button
              type="primary"
              size="large"
              class="submit-btn"
              :loading="loading"
              @click="doRegister"
            >
              立即注册
            </el-button>
          </el-form>

          <div class="form-foot">
            <template v-if="!allowRegister">
              本系统采用企业内部邀请制，如需开通账号或重置密码请联系系统管理员。
            </template>
            <template v-else>
              登录即表示您遵守公司信息安全与知识库访问规范。
            </template>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  min-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: radial-gradient(circle at 15% 20%, #eef2ff 0%, #f6f7fb 46%, #f1f5f9 100%);
  overflow: hidden;
  box-sizing: border-box;
}

.bg-orb {
  position: absolute;
  border-radius: 50%;
  filter: blur(80px);
  pointer-events: none;
  opacity: 0.45;
}

.orb-1 {
  width: 420px;
  height: 420px;
  background: #c7d2fe;
  top: -120px;
  left: -80px;
}

.orb-2 {
  width: 360px;
  height: 360px;
  background: #ddd6fe;
  bottom: -100px;
  right: -60px;
}

.login-shell {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 960px;
  min-height: 580px;
  display: grid;
  grid-template-columns: 1.08fr 1fr;
  background: #ffffff;
  border-radius: 20px;
  border: 1px solid rgba(226, 232, 240, 0.9);
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.1), 0 4px 16px rgba(79, 70, 229, 0.06);
  overflow: hidden;
}

/* ---- 左侧品牌展示面板 ---- */
.brand-panel {
  position: relative;
  padding: 44px 40px 32px;
  background: linear-gradient(150deg, #1e1b4b 0%, #312e81 48%, #4f46e5 100%);
  color: #ffffff;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  overflow: hidden;
}

.brand-glow {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(circle at 85% 15%, rgba(165, 180, 252, 0.28) 0%, transparent 45%),
    radial-gradient(circle at 15% 88%, rgba(99, 102, 241, 0.35) 0%, transparent 50%);
  pointer-events: none;
}

.brand-top {
  position: relative;
  z-index: 1;
}

.brand-badge {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 6px 14px 6px 8px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.12);
  border: 1px solid rgba(255, 255, 255, 0.18);
  backdrop-filter: blur(6px);
  font-size: 13px;
  font-weight: 600;
}

.badge-icon {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.2);
  display: grid;
  place-items: center;
  font-size: 14px;
}

.hero-title {
  margin: 28px 0 12px;
  font-size: 27px;
  font-weight: 700;
  line-height: 1.35;
  letter-spacing: -0.02em;
}

.hero-sub {
  margin: 0 0 32px;
  font-size: 14px;
  line-height: 1.65;
  color: rgba(224, 231, 255, 0.85);
}

.feature-list {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.feature-item {
  display: flex;
  align-items: flex-start;
  gap: 13px;
}

.feature-icon {
  width: 34px;
  height: 34px;
  flex: none;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.12);
  border: 1px solid rgba(255, 255, 255, 0.16);
  display: grid;
  place-items: center;
  font-size: 16px;
  color: #e0e7ff;
  margin-top: 2px;
}

.feature-title {
  font-size: 14px;
  font-weight: 600;
  color: #ffffff;
  margin-bottom: 3px;
}

.feature-desc {
  font-size: 12.5px;
  line-height: 1.55;
  color: rgba(224, 231, 255, 0.78);
}

.brand-foot {
  position: relative;
  z-index: 1;
  margin-top: 32px;
  padding-top: 16px;
  border-top: 1px solid rgba(255, 255, 255, 0.14);
  display: flex;
  justify-content: space-between;
  gap: 12px;
  font-size: 11.5px;
  color: rgba(224, 231, 255, 0.68);
}

/* ---- 右侧登录面板 ---- */
.form-panel {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 44px 42px;
  background: #ffffff;
}

.form-wrap {
  width: 100%;
  max-width: 348px;
}

.mobile-brand {
  display: none;
  align-items: center;
  gap: 10px;
  margin-bottom: 24px;
  font-size: 16px;
  font-weight: 700;
  color: var(--el-text-color-primary);
}

.mobile-logo {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: linear-gradient(135deg, #4f46e5, #6366f1);
  color: #ffffff;
  display: grid;
  place-items: center;
}

.form-head {
  margin-bottom: 24px;
}

.form-title {
  margin: 0;
  font-size: 24px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  letter-spacing: -0.02em;
}

.form-sub {
  margin: 8px 0 0;
  font-size: 13.5px;
  color: var(--el-text-color-secondary);
  line-height: 1.5;
}

.mode-switch {
  display: grid;
  grid-template-columns: 1fr 1fr;
  padding: 4px;
  margin-bottom: 22px;
  background: #f3f4f8;
  border-radius: 10px;
}

.switch-btn {
  height: 34px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--el-text-color-secondary);
  font-size: 13.5px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.switch-btn.active {
  background: #ffffff;
  color: var(--el-color-primary);
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.auth-form :deep(.el-form-item__label) {
  font-size: 13px;
  font-weight: 500;
  color: #374151;
  padding-bottom: 4px;
}

.auth-form :deep(.el-input__wrapper) {
  border-radius: 10px;
  padding: 4px 12px;
  box-shadow: 0 0 0 1px #e2e8f0 inset;
  transition: box-shadow 0.15s ease;
}

.auth-form :deep(.el-input__wrapper.is-focus) {
  box-shadow: 0 0 0 1.5px var(--el-color-primary) inset, 0 0 0 4px rgba(79, 70, 229, 0.12);
}

.submit-btn {
  width: 100%;
  height: 44px;
  margin-top: 8px;
  border-radius: 10px !important;
  font-size: 15px;
  font-weight: 600;
  background: linear-gradient(135deg, #4f46e5 0%, #6366f1 100%) !important;
  border: none !important;
  box-shadow: 0 6px 16px rgba(79, 70, 229, 0.28) !important;
  transition: transform 0.12s ease, box-shadow 0.15s ease !important;
}

.submit-btn:hover {
  transform: translateY(-1px);
  box-shadow: 0 8px 20px rgba(79, 70, 229, 0.36) !important;
}

.form-foot {
  margin-top: 24px;
  padding-top: 16px;
  border-top: 1px solid var(--el-border-color-lighter);
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
  text-align: center;
}

@media (max-width: 820px) {
  .login-shell {
    grid-template-columns: 1fr;
    max-width: 440px;
    min-height: auto;
  }
  .brand-panel {
    display: none;
  }
  .mobile-brand {
    display: flex;
  }
  .form-panel {
    padding: 36px 28px;
  }
}
</style>
