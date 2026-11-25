import axios from 'axios'
import { ElMessage } from 'element-plus'

// V2.0 标准 RESTful 协议：使用真实 HTTP 状态码（400/401/403/404/409/422/429/500/502/503），
// 同时保留响应体统一信封 { code, message, data } 表达细分业务码。
const http = axios.create({
  baseURL: '/api',
  // Agent 一次问答可能调 3 次大模型（判定 + 评估 + 生成），比纯 RAG 慢得多，
  // 后端单次 LLM 超时是 60s，所以这里要留够；默认的 0（不超时）会一直转圈。
  timeout: 180000,
})

const TOKEN_KEY = 'ekg_token'

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function setToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token)
  else localStorage.removeItem(TOKEN_KEY)
}

function toLogin() {
  setToken('')
  // 用 hash 跳转而不是 import router：拦截器里引 router 会形成循环依赖
  if (window.location.hash !== '#/login') window.location.hash = '#/login'
}

// 页面首屏常常并发好几个请求，token 过期时它们会**一起**失败。
// 不去重的话用户会看到同一句"登录已过期"连弹三四遍。
let expiryNotifiedAt = 0
const EXPIRY_NOTIFY_INTERVAL = 3000   // 3 秒内只提示一次

function notifyExpired(message) {
  const now = Date.now()
  const first = now - expiryNotifiedAt > EXPIRY_NOTIFY_INTERVAL
  expiryNotifiedAt = now
  if (first) ElMessage.error(message || '登录已过期，请重新登录')
  toLogin()   // 跳转无论如何都要做（幂等：已在登录页就不动）
}

http.interceptors.request.use((config) => {
  const token = getToken()
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

http.interceptors.response.use(
  (resp) => {
    const body = resp.data
    // 非标准响应（比如拿到了静态文件）直接放行，避免误判
    if (!body || typeof body.code !== 'number') return body

    if (body.code === 0) return body

    if (body.code === 40100) {
      // 登录过期：清掉本地 token 并回登录页，不要在每个页面各写一遍
      notifyExpired(body.message)
    } else {
      // 其余错误码（40000 参数 / 40300 权限 / 5000x 服务端…）统一弹提示。
      // 后端已经把细节收敛成一句人话，这里直接展示即可。
      ElMessage.error(body.message || `请求失败（code=${body.code}）`)
    }
    return Promise.reject(new Error(body.message || 'business error'))
  },
  (err) => {
    // ① 服务端返回了标准 RESTful 错误状态码（4xx / 5xx）
    if (err.response) {
      const status = err.response.status
      const body = err.response.data
      const code = typeof body?.code === 'number' ? body.code : null
      const msg = body?.message || `请求失败（HTTP ${status}）`

      if (status === 401 || code === 40100) {
        notifyExpired(body?.message)
      } else {
        ElMessage.error(msg)
      }
      const wrapped = new Error(msg)
      wrapped.status = status
      wrapped.code = code
      wrapped.data = body?.data
      return Promise.reject(wrapped)
    }

    // ② 连 HTTP 层都没成功：后端没起、代理没通、或请求超时
    const msg =
      err.code === 'ECONNABORTED'
        ? '请求超时：这个操作比较慢，请稍后重试'
        : '无法连接后端服务，请确认后端服务已启动'
    ElMessage.error(msg)
    return Promise.reject(err)
  }
)

export default http
