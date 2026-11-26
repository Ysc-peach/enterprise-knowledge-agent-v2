# 企业知识库智能 Agent（V2.2）

面向企业内部文档的生产级 RAG + Agent 知识中枢：支持 PDF / Word / **Excel（`.xlsx`）** / Markdown / TXT 接入、结构感知 **Parent-Child 父子分层索引**、**部门/用户组 RBAC 检索期权限隔离**、**LangGraph 多步流式 Agent** 与 **Bad Case 差评运营飞轮**。

> 版本发布说明：[V2.0 生产基础盘](docs/V2.0_RELEASE_NOTES.md) · [V2.1 RAG 精度与 Agent v2](docs/V2.1_RELEASE_NOTES.md) · [V2.2 组织权限与运营飞轮](docs/V2.2_RELEASE_NOTES.md)

---

## 核心能力（V2.0 ~ V2.2 全景）

| 模块 | 能力 |
|---|---|
| 认证、安全与 SSO | 标准 RESTful HTTP 状态码 + `{code, message, data}` 信封；JWT 密码指纹即时吊销；登录/注册按 IP+账号防爆破锁定；自助改密（`/auth/change-password`）；`AuthProvider` 协议与 `user_identities` SSO 预留 |
| 组织权限（部门/用户组 RBAC） | 系统角色（admin / employee）+ 树形部门/用户组（`user_groups`）+ 知识库个人/按组批量授权（read / write / admin）；单权威合并取最高权限；撤权后历史回放/回灌/滚动摘要**三层压制**立即生效 |
| 文档生命周期与异步 Worker | 支持 PDF / Word（保留标题层级与表格）/ **Excel（`.xlsx` 按 Sheet 表头保真）** / TXT / Markdown；SHA256 同库防重、版本标签、升版取代（`supersede`）、废止/恢复（`retire`）、鉴权原文件下载；`StorageBackend`（Local/S3）+ Redis/DB 持久化异步 `ingestion_jobs` Worker（`python -m app.worker`）与租约超时自愈 |
| 结构感知 Parent-Child 检索 | `ParserRegistry` + `ChunkingStrategy`（`FixedChunker` 基线 / `StructureParentChildChunker` 默认）：层级 `section_path`、超长表格跨块自动保表头、章节上下文向量增强、小块高精度召回 + 父章节去重回拼；`RetrieverBackend`（Milvus 向量 + MySQL 关键词）+ **按知识库热加载专有词典** + RRF 融合 + BGE-Reranker 精排 |
| 智能问答与 Agent v2 | 统一 `QaGateway`（FAQ 闸门 → RAG / Agent）；多轮指代消解改写（`rewrite_query`）；LangGraph 状态机（`ToolRegistry` + Pydantic Structured Outputs + `FENCE_QUOTE` 围栏证据评估 + `get_stream_writer()` **逐字 SSE 流式输出**）；正文 `[n]` 可点击行内溯源、右侧抽屉支持**展开完整父章节**与前后邻块导航 |
| FAQ 与 Bad Case 运营飞轮 | FAQ 支持**确定性归一化匹配 + 同义问法（`aliases`）**，命中零 Token 秒返；管理员「质量运营」页提供 **Bad Case 差评工作台**（筛选排查、标记处置状态、**一键转 FAQ**、**一键导出评测用例 JSON**） |
| 全公司看板与可观测性 | 无正文 `qa_telemetry` 表支撑管理员全员趋势、活跃人数、FAQ 省钱占比、Token/USD 成本与 P50/P95/TTFT 看板；全链路 `X-Request-ID` 日志关联；标准 Prometheus `/api/metrics` 抓取端点；管理操作审计（`audit_logs`）与向量库/关键词路自检 |

---

## 真实消融基准数据（`evaluation/run_v2_ablation.py`）

以下数据均在真实 **BGE-M3** 向量模型与 **DeepSeek (`deepseek-flash`)** 模型上运行得出（完整报表见 [`docs/benchmarks/v2_ablation_report.json`](docs/benchmarks/v2_ablation_report.json)）：

### 1. 切分与父子分层索引消融（制度类 34 文档 / 76 可答用例 + 制造业 25 文档 / 78 可答用例）

| 语料集 | 策略 | 切块数 | `section_path` 覆盖率 | Doc Hit@1 | Doc Hit@5 | Quote Hit@5 | 表格条款 Quote Hit@5 |
|---|---|---:|---:|---:|---:|---:|---:|
| `policy`（企业制度） | `Fixed(600/100)`（V1 基线） | 52 | 0.0% | 88.16% | 98.68% | 98.68% | 100.0% (2 题) |
| `policy`（企业制度） | `Structure-Child(350/60)` | 83 | 100.0% | 85.53% | 100.0% | 98.68% | 100.0% (2 题) |
| `policy`（企业制度） | **`Structure+Ctx+Parent`（V2.1）** | 83 | **100.0%** | **88.16%** | **98.68%** | **98.68%** | **100.0%** (2 题) |
| `manufacturing`（制造工艺） | `Fixed(600/100)`（V1 基线） | 139 | 0.0% | 69.23% | 96.15% | 74.36% | 74.58% (59 题) |
| `manufacturing`（制造工艺） | `Structure-Child(350/60)` | 315 | 100.0% | 65.38% | 94.87% | 76.92% | 77.97% (59 题) |
| `manufacturing`（制造工艺） | **`Structure+Ctx+Parent`（V2.1）** | 315 | **100.0%** | **69.23%** | **96.15%** | **88.46% (+14.10pp)** | **93.22% (+18.64pp)** |

> **关键结论**：在短文档制度语料上保持零回退；在长文档、多表格的制造工艺语料上，纯小块虽提升表格召回但损失章节语境（Doc Hit@1 下降），而 **章节路径向量增强 + 父子回拼** 不仅完全恢复 Doc Hit@1，还将整体原文依据命中率提升 **+14.10 个百分点**、59 道表格参数题命中率从 74.58% 跃升至 **93.22%（+18.64pp）**。

### 2. 多轮指代改写与流式首字延迟（TTFT）实测

| 评测项 | 样本数 | 基线（关闭） | V2.1 开启后 | 说明 |
|---|---:|---:|---:|---|
| 多轮指代/省略追问（`anaphora_ellipsis`） | 15 | 93.33% | **100.0%** (+6.67pp) | 如「那病假呢？」「它的发票有提交期限吗？」 |
| 条件细化追问（`condition_refinement`） | 13 | 84.62% | **100.0%** (+15.38pp) | 如「如果超过 5 天呢？」「总监级别呢？」 |
| 跨话题切换防污染（`topic_switch`） | 12 | 100.0% | **100.0%** (0 污染) | 验证切换新话题不错误拼接旧上下文 |
| 多轮总通过率（[`multiturn.json`](evaluation/datasets/multiturn.json)） | 40 | 92.50% | **100.0%** (+7.50pp) | 平均改写耗时 `953 ms`（首轮无历史 0 开销） |
| 流式 TTFT 首字延迟（`deepseek-flash`） | 实测 | 整段等待 `2,704 ms` | 首字到达 **`1,086 ms`** | 用户感知等待降低 **59.8%** |

---

## 技术栈

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + SQLAlchemy 2.x + Pydantic v2 + PyMySQL + openpyxl，Python 3.12 |
| 业务存储与队列 | MySQL 8（含 `document_parent_chunks`、`ingestion_jobs`、`user_groups`、`qa_telemetry` 等）+ Redis 7（限流 + 异步任务队列） |
| 向量存储 | Milvus 2.6（只存向量与定位字段，**不存正文**；支持 `query_iterator` 大规模自检） |
| 对话模型 | DeepSeek `deepseek-flash`（支持流式输出与 Pydantic Structured Outputs） |
| 向量 / 重排 | BGE-M3（1024 维）、BGE-Reranker-v2-M3，通过 OpenAI 兼容 API 调用 |
| 编排与扩展 | LangGraph（Agent 状态机 + `get_stream_writer()` 逐字流式）、`ParserRegistry` / `ChunkingStrategy` / `RetrieverBackend` / `StorageBackend` / `ChannelAdapter` / `AuthProvider` / `ToolRegistry` |
| 前端 | Vue 3 + Vite + Element Plus + Pinia + Vue Router + `markdown-it` + `DOMPurify`（现代 Indigo AI 办公风） |

---

## 架构

分层：`api` → `services` → `repositories` → `db`，配合可插拔扩展层 `rag/{parsers,chunkers,retrievers}` / `agent` / `channels` / `storage` / `auth` / `ingestion`。

```
HTTP / IM 请求（X-Request-ID 中间件 + Prometheus /api/metrics）
   │
   ├─ api/            标准 RESTful 路由 + 鉴权 / 防爆破限流依赖
   │
   ├─ services/       业务编排与事务边界
   │    ├─ qa_gateway         统一问答网关（FAQ 归一化闸门 → RAG / Agent + 无正文遥测）
   │    ├─ rag_service        多轮改写 → 混合检索 → 父章节回拼 → 流式生成
   │    ├─ agent_service      Agent 编排 + LangGraph custom token 流透传 + 审计落库
   │    ├─ vector_service     ★检索期权限过滤（个人+部门组）+ 动态库词典 + 两段式检索
   │    ├─ ingestion_service  Redis + DB 持久化异步任务队列（python -m app.worker）
   │    ├─ group_service      树形部门/用户组管理与知识库按组授权
   │    └─ feedback_ops_service / telemetry_service（Bad Case 飞轮与全员成本看板）
   │
   ├─ agent/          LangGraph v2 状态机（ToolRegistry + Structured Outputs）
   │    rewrite_query → analyze ─(skip/list/docs/search)─→ retrieve ↔ evaluate(FENCE_QUOTE)
   │                                                          └─→ generate(逐字流式) → END
   │
   ├─ rag/            ParserRegistry(.xlsx/.docx/.pdf) · ChunkingStrategy(Parent-Child) · RetrieverBackend
   ├─ repositories/   数据访问（只 flush，不 commit）
   └─ db/             Engine / Session / Alembic 迁移（M1~M6）
```

---

## 快速开始

**前置**：Python 3.12、MySQL、Milvus（standalone 即可，本机一条 compose 命令起：见
[`deploy/README.md`](deploy/README.md)）、一个对话模型的 API Key、
一个向量 / 重排模型的 API Key（可以是同一家服务商）。

```bash
python -m venv .venv
.venv/Scripts/activate                 # Windows；Linux/macOS 用 source .venv/bin/activate
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com

cp .env.example .env                   # 然后填写数据库、Milvus 与两个 API Key
alembic upgrade head                   # 建表（**必须**，详见下面第 8 节）
python main.py                         # 或 uvicorn main:app --reload
```

**建表由迁移负责**（`alembic upgrade head`）：空库能一路建到底，老库因为版本已 stamp 在基线上
不会被重复建。启动时只**校验**表齐不齐 —— 缺表会明确报错并提示先跑迁移，而不是偷偷
`create_all`（理由见第 8 节）。角色与 `.env` 里配置的初始管理员仍由启动流程幂等播种。

**启动前端**（另开一个终端）：

**启动前端**（另开一个终端）：

```bash
cd frontend
npm ci                                 # 按 lockfile 精确安装（版本已固定，可重现）
npm run dev                            # http://127.0.0.1:5173
```

> **装不上时看这里**：项目 `.npmrc` 把源指向了 `registry.npmmirror.com`（国内快）。
> 但镜像偶尔会缺某个新版本包（实测踩过一次：`@babel/parser@7.29.9` 在镜像上还没有），
> 此时会报 `ETARGET: No matching version found`。**加一个参数走官方源即可**：
>
> ```bash
> npm ci --registry=https://registry.npmjs.org
> ```
>
> （注意 `npm ci` 同样会受 `.npmrc` 影响 —— npm 的 `replace-registry-host` 默认会把
> lockfile 里的 registry 地址替换成当前配置的源，所以不能指望靠 lockfile 绕开镜像。）

前端把 `/api` 通过 Vite 代理转发到 `127.0.0.1:8000` —— **走的是同源调用，后端不需要配 CORS**，
而且和将来的生产部署（同域反代）形态一致。生产构建用 `npm run build`。

- 正式前端：`http://127.0.0.1:5173`（`vite.config.js` 里显式绑了 IPv4 的 `127.0.0.1`）
- 接口文档：`http://127.0.0.1:8000/docs`
- 后端调试台：`http://127.0.0.1:8000/devtools/`（单文件、直接打接口，排障用）
- 检索调试（管理员菜单「检索调试」）：只检索不调模型，看双路召回/融合/重排的原始结果

**测试**：

```bash
pytest -q                                          # 单元测试（不打任何真实外部接口）

# 集成测试默认全部跳过（它们依赖外部服务：真实 Milvus / Redis / 真 MySQL，放进主测试集
# 会因为"服务没开机"变成一片红，别人 clone 下来第一件事就是测试全挂）。
# 本机起 Milvus 见 `deploy/README.md`（一条 compose 命令，含 Docker Hub 不通时的镜像站走法）。
# 三个开关分别打开：
RUN_MILVUS_INTEGRATION=1 pytest tests/test_vectors_integration.py -v    # 连真实 Milvus
RUN_REDIS_INTEGRATION=1  pytest tests/test_limiter_integration.py -v    # 连真实 Redis
RUN_MYSQL_INTEGRATION=1  pytest tests/test_migrations.py -v             # 迁移 drift 检查（连真实 MySQL）
RUN_MYSQL_INTEGRATION=1  pytest tests/test_mysql_hybrid.py -v           # 关键词路 FULLTEXT 真库行为
RUN_MYSQL_INTEGRATION=1  pytest tests/test_eval_mysql_backend.py -v     # 评测跑在真 MySQL 上（建语料→检索→清理）

# 一起开（需要相应服务都在跑）
RUN_MILVUS_INTEGRATION=1 RUN_REDIS_INTEGRATION=1 RUN_MYSQL_INTEGRATION=1 pytest -v
```

**前端也有一条零依赖的测试链**（`node:test`，不用装任何东西，与后端测试相互独立）：

```bash
cd frontend
npm test                       # = node --test "src/**/*.test.js"
```

它只覆盖从 `.vue` 里抽出来的**纯逻辑**（`src/utils/` 五个模块：答案性质映射 /
导出 Markdown / 记忆开关 / 趋势图坐标 / Chat 载荷与消息整形），**不测组件渲染与交互** ——
那是另一条防线（dev-only 的 SSE mock，见「已知限制」）。**改了 `src/utils/` 下任何文件，
提交前跑一次它。**

### 🔴 改了模型或迁移之后，必须多做一步

```bash
RUN_MYSQL_INTEGRATION=1 pytest tests/test_migrations.py -v   # 别跳过
alembic upgrade head                                         # 把真库推到代码 head
```

**`pytest -q` 全绿不算过。** 原因是：测试库是 **SQLite 内存库 + `create_all` 照模型现建**，
它永远与模型自洽 —— 所以它抓不到"代码 head 与真库版本不一致"这件事。
`test_migrations.py` 里的 drift 用例就是为此存在的，但它默认跳过（要连真 MySQL）。

这不是理论风险：2026-10-13 有 5 个 commit 就是这么漏过去的 —— 本地 SQLite 375 条全绿，
而真库停在 `6f5b38de538b`、代码 head 已到 `c7e2a94b6d18`，
三个新接口在真库上全是 `Unknown column` / `Table doesn't exist`。
**没在真库跑过的迁移，等于没验证过。**

---

## 接口一览

所有接口前缀 `/api`，采用**标准 RESTful HTTP 状态码**（`200 / 400 / 401 / 403 / 404 / 405 / 409 / 422 / 429 / 500 / 502 / 503`）并保持统一 JSON 信封 `{"code": 0, "message": "success", "data": ...}`，鉴权用 `Authorization: Bearer <token>`，全链路透传 `X-Request-ID` 响应头。

> 以下列出主要端点（含 V2.0~V2.2 新增接口，完整 OpenAPI 见 `/docs`）：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` · `/auth/login` · `/auth/change-password` · GET `/auth/me` · `/auth/config` | 登录（IP+账号防爆破锁定）/ 自助改密（立即作废旧 JWT）/ 当前用户 / 公开配置；`/auth/register` 默认关闭（`403`） |
| GET · POST · PUT · DELETE | `/groups` · `/groups/{id}/members` | **部门/用户组管理**（系统管理员，支持树形上级防环与成员管理） |
| GET · POST · PUT · DELETE | `/knowledge` · `/knowledge/{id}` | 知识库列表（含文档数与更新时间）/ 创建 / 修改 / 删除 |
| GET · POST · DELETE | `/knowledge/{id}/members` · `/knowledge/{id}/group-grants` | 个人成员授权与**按部门/用户组批量授权**（合并取最高权限） |
| GET · PUT | `/knowledge/{id}/lexicon` | 按知识库热加载专有领域词典（最多 500 词） |
| POST | `/knowledge/{id}/vectorize` · `/knowledge/{id}/vectorize-async` | 同步 / **异步可追踪**批量向量化整库 |
| POST · GET · PATCH · DELETE | `/documents/upload` · `/documents/{id}` · `/metadata` · `/supersede` · `/retire` · `/retry` · `/download` | 文档全生命周期管理（含 `.xlsx` 解析、SHA256 去重、版本取代、废止恢复、失败重试、鉴权下载） |
| GET · POST | `/jobs` · `/jobs/{id}` · `/jobs/{id}/retry` | 持久化异步摄取/向量化任务队列监控与重试 |
| POST | `/search` · `/chat` · `/chat/stream` · `/agent/chat` · `/agent/chat/stream` | 检索调试 / 统一问答网关（FAQ 归一化闸门 → RAG 或逐字流式 Agent） |
| GET | `/chunks/{id}` | 引用溯源（返回完整正文、`section_path`、`parent_content`、前后邻块 ID） |
| GET · POST · PATCH · DELETE | `/faqs` · `/faqs/{id}` | 常见问题（支持归一化防重与 `aliases` 同义问法） |
| POST · GET | `/messages/{id}/feedback` | 员工对回答打分（有用/没用 + 原因备注，upsert） |
| GET · PATCH · POST | `/admin/feedbacks` · `/admin/feedbacks/{id}` · `/to-faq` · `/export-eval` | **Bad Case 运营工作台**（筛选排查、标记处置状态、一键转 FAQ、导出评测用例 JSON） |
| GET | `/admin/analytics/overview` | **全公司运营与 Token 费用看板**（无正文遥测聚合：趋势、活跃人数、FAQ 占比、费用、P50/P95/TTFT） |
| GET | `/health` · `/metrics` · `/vector/health` · `/audit` | 依赖健康检查（异常返 503）/ **Prometheus 0.0.4 监控指标** / 向量与关键词路自检 / 管理审计 |

### 错误码与 HTTP 状态码映射

V2.0 起全栈已对齐标准 RESTful HTTP 状态码，同时保留 `body.code` 细分业务错误码（`4xxxx` 对应 `4xx`，`5xxxx` 按依赖组件细分，便于快速区分 MySQL / Redis / Milvus / LLM / Embedding 故障）：

| code | 含义 | 备注 |
|---|---|---|
| 40000 | 参数错误 | 含请求体校验失败 |
| 40100 | 未认证 | 缺 / 无效 token、已过期 |
| 40300 | 无权限 | 已登录但对该资源权限不足 |
| 40400 | 不存在 | **也用于"不是你的"** —— 见下方说明 |
| 40500 | 方法不允许 | |
| 40900 | 资源配额已达上限 | 例如会话数达到 `CONVERSATION_MAX_PER_USER` |
| 42900 | 请求过于频繁 | 触发了限流 |
| 50000 | 服务端通用错误 | |
| 50001 | 文件处理失败 | 解析 / 落盘 |
| 50002 | MySQL 异常 | |
| 50003 | Redis 异常 | |
| 50004 | Milvus 异常 | |
| 50005 | LLM 调用失败 | 对话模型（DeepSeek） |
| 50006 | 工具调用失败 | Agent 侧 |
| 50007 | Embedding / Rerank 失败 | 向量模型（硅基流动，与 LLM 不是同一家） |
| 59999 | 未知错误 | |

> 40400 为什么也用来表示"无权访问"：如果"不存在"和"不归你"给不同的码或不同的文案，
> 遍历 id 比对响应就能探出系统里有哪些资源。同理，会话接口对别人的 id 一律报
> 「会话不存在」。**这是刻意的省略，不是漏了 40300。**

> **V2.0 协议升级说明**：项目早期曾采用「HTTP 恒 200 + `body.code`」，在 V2.0 重构中已全栈升级为**标准 RESTful HTTP 状态码 + 统一 JSON 信封**（前端 `http.js`、`stream.js`、Docker healthcheck 与全套测试均已同步更新），接入网关限流、APM 监控与负载均衡探活更符合行业规范。

以 `app/core/response.py` 的 `ErrorCode` 与 `exceptions._HTTP_STATUS_TO_ERROR_CODE` 为准。

---

## 几个关键设计

### 1. 权限过滤发生在**检索阶段**，不是查完再筛

允许访问的知识库 id 会被拼成 Milvus 的过滤表达式（`knowledge_base_id in [...]`），
在向量检索时就完成过滤 —— 而不是"先全量检索、再在应用层丢掉没权限的"。
后者既有性能问题，也有把无权内容带进内存/日志的风险。

请求里传的 `kb_ids` 只是"想缩小范围"的意图，会和用户的真实权限**求交集**；
交集为空时**直接返回空结果**，一次 Milvus 都不查 —— 绝不退化成"不过滤搜全库"。

### 2. 两段式检索：召回与精度分工，且**重排失败必须降级**

```
向量召回 RAG_CANDIDATE_K 条（默认 20，保召回率）
   → BGE-Reranker 精排 → 取前 RAG_TOP_K 条（默认 5，保精度）
```

重排服务失败时**退回向量分数顺序继续**，整条问答不会失败 —— 这与 embedding 的处理**相反**：
embedding 挂了就拿不到查询向量、根本无法检索，必须失败；而重排只是"锦上添花"。
响应里带 `reranked` 与未重排原因，能看出这次到底排没排。

### 3. Agent 用状态机：路由（检索 / 文档任务 / 清单 / 直答）与循环都由图表达

这是顺序调用表达不了的东西：它需要**条件分支 + 回到上一步的循环 + 跨轮累积的状态**。
LangGraph 把这三样变成显式的东西 —— 图长什么样，决策逻辑就长什么样，可以被画出来、被测试、被讲清楚。

```
analyze ──SKIP──→ generate → END
   │
   ├─ SEARCH → retrieve → evaluate ──够──→ generate → END
   │                         │
   │                      不够且没到轮数上限
   │                         └──────→ 回到 retrieve
   │
   ├─ DOCS → fetch_docs → generate → END
   │        （取点名文档的全文：总结 / 对比；
   │          没拿到整篇的名字**按名字补检索**（缺的那半边不会静默消失）、
   │          全部落空才回落原句检索 —— 误判的代价约等于零）
   │
   └─ LIST → list_docs → END
            （文档清单："我们都有哪些制度文档" —— 目录是确定性数据，
              节点里直接拼好答案就结束，**不经模型**，与 FAQ 命中即返回同一条思路）
```

**三件工具，对应三种"取数能力"**（不按任务类型切 —— 总结/对比/提取本质都是
"拿到内容 + 用不同提示词生成"，按任务切成多个工具只会重叠；判断标准很简单：
把工具去掉，对应的那类问题就**答不了**，而不是"答得差一点"）：

- `search_knowledge`：语义 + 关键词**混合检索**（问内容，如"年假几天"）；
- `get_document`：按文档名取**全文**（点名文档的任务，如"对比考勤和报销制度"）。
  名字匹配**逐级剥尾缀、逐级试**（"考勤管理制度" → "考勤管理" → "考勤" →
  《员工考勤与休假管理制度》），只取 completed 的文档（处理中的文档命中的是上一轮旧切块），
  同名多份取最新上传的那份；一份整篇都没拿到时**按缺失的名字补检索**
  —— LIKE 匹配是本地查询、零成本，所以"模型多判成 DOCS"的代价约等于零；
  全部落空才回落按原句检索（最后的保底）。
- `list_documents`：列可见范围内的文档清单（元数据查询："我们都有哪些制度文档"）。
  答案由 `list_docs` 节点直接拼出（不经模型），超 50 份截断并如实说明。

**文档任务的预算不变量**：进上下文的正文总量 + 每块标题余量 ≤ `RAG_MAX_CONTEXT_CHARS`。
份数多到单份预算撑不住时**少取几份**（被裁的名字降级为检索片段），而不是抬高单份预算 ——
抬高会悄悄推翻不变量，下游会静默丢掉整块，"对比"就变成"只看第一份"。
未命中 / 被裁 / 被截断 / 有歧义的名单进 `doc_notes`，生成时**如实告知用户缺了什么**。

⚠️ 两组"不短路"的词：**文档任务词**（对比/总结…）与**清单问法**
（哪些×文档/文件/资料）命中时**不走业务词的规则捷径**，交给模型区分 ——
否则"我们都有哪些**制度**文档"会被"制度"这个词短路成 SEARCH，LIST 分支永远走不到（实测踩过）。

同时设了**三道成本闸门**（Agent 比纯 RAG 多调几次模型）：

1. `AGENT_MAX_ITERATIONS` —— 最多检索几轮，到顶强制生成；文档任务另有：最多取 3 份、预算不变量（见上）；
2. 判定节点输出极短（`max_tokens` 8~32）—— 一个指令以内，不给它长篇大论的机会；
3. `recursion_limit` —— LangGraph 自带的兜底。

另外两条降级方向是**刻意相反**的：判定节点（analyze）失败 → 默认**去检索**（宁可多花钱也不凭空答）；
评估节点（evaluate）失败 → 默认**收手**（不因为解析失败反复烧钱）。

### 3b. 检索为什么要加关键词路（混合检索 + RRF）

纯向量检索是**语义匹配**，对"编号 / 型号 / 专有名词"（ISO27001、SQL-2000）不敏感 ——
字面精确出现的内容反而不容易被召回。这是向量检索的已知短板，不是调参能解决的。

所以检索走**双路召回**：

- **向量路**：BGE-M3 → Milvus 余弦召回（语义）；
- **关键词路**：jieba 提词 → MySQL **FULLTEXT ngram** 索引召回（`MATCH ... AGAINST`），
  按命中词数排序。2026-10-15 从 LIKE 全表扫升级为全文索引（迁移 `d9e4f1a2b3c5`）——
  块数上到几万后逐行扫会肉眼可见地慢；SQLite 测试环境没有这个特性，repo 按方言
  分派、继续走 LIKE 分支，两套排序口径逐字一致。
  **召回语义也一致（完整词命中才进候选）**：ngram_token_size=2 会把查询切成二元组，
  NATURAL LANGUAGE MODE 任一片段命中即召回 —— 于是"只共享 2-gram、不含完整词"的块
  也会带着 hit_count=0 混进来（2026-10-15 评审实锤 + 真库复现：查 ISO27001 曾召回
  9 行、8 行 hit=0）。这些 0 分行会参与 RRF、把向量路真命中挤出 candidate_k，
  正好打在"关键词路补编号/专名词短板"的立项目标上。修法：MySQL 分支返回前
  按 `hit_count>0` 过滤（INSTR 已经在算，零成本）；LIKE 的 OR 条件天然保证 ≥1，不用过滤。

两路候选按 **RRF（Reciprocal Rank Fusion）** 融合：只看得名次、不看分数 ——
两条路的分数不可比（余弦相似度 vs 词项覆盖率），归一化加权要拍脑袋配权重；
RRF 是"两路都靠前就最靠前"的无参融合，工程上最稳。

四个工程细节：

1. **jieba 需要领域词表**：通用词典把"年假"切成"年 / 假"（实测）——
   建了一份制度领域词表（假期 / 薪酬 / 考勤 / 流程…），初始化时 `add_word`，
   关键词路对业务词才真正可用；词表构建在服务启动时预热（`warmup`），
   不让第一个提问白等那一次 ~0.8s；
2. **关键词路空跑对融合透明**：提不出词（全是虚词）或没命中就返回空，
   融合自动退化成纯向量原顺序 —— 这条路的失败模式是"没有贡献"，不是"拖垮检索"；
3. **权限与状态口径和向量路完全一致**：两路都只认 completed 文档、
   都用"与用户权限求过交集"的 kb 范围（关键词路自己不做权限判断，范围由检索层传入）；
4. **召回来源可分辨**：每条结果带 `retrieval_path`（vector / keyword / both）——
   仅关键词命中的分数是**词项覆盖率**（不是余弦相似度），前端把它显示为「关键词匹配」，
   不混叫"相似度"；
5. **MySQL 分支只有真库用例保护**：SQLite 没有 FULLTEXT ngram，所以默认跑的全量测试
   全跑在 LIKE 分支上 —— **改关键词路必须 `RUN_MYSQL_INTEGRATION=1 pytest
   tests/test_mysql_hybrid.py -v`**（那里钉着召回 / 排序 / 范围 / 2-gram 过滤四条）。

开关：`RAG_HYBRID_ENABLED`（默认开）；关掉即退回纯向量（对照排查用）。
`tests/test_hybrid.py` 钉着最关键的一条：**向量路全空时（Milvus 故障 / 重灌前），
关键词路能把字面命中的内容兜住** —— 以及它不会成为权限旁路。

### 3c. 性能基准

`scripts/benchmark.py` 把"系统有多快"变成可复现的数字（分段计时，与线上同一条链路）：

```
.venv\Scripts\python.exe scripts\benchmark.py            # 全链路（需 LLM API 可达）
.venv\Scripts\python.exe scripts\benchmark.py --skip-llm # 只测检索 + 重排
```

2026-10-15 实测（24 次完整链路，串行单用户）：检索段 P50 ≈ 100ms、
重排段 P50 ≈ 1.1s（瓶颈在硅基流动 rerank API）；生成段当时 DeepSeek API 不可达
未测到，报告 `docs/benchmark_2026-10-15.md` 如实标注。数字随负载波动，
以最新一次运行为准，旧报告留档做历史对照。

### 4. Milvus 只存向量与定位字段，正文留在 MySQL

collection 里只有 `chunk_id`（主键）/ `document_id` / `knowledge_base_id` / `page_number` / `vector`。
用 MySQL 的 chunk_id 当主键还有个好处：**写入天然幂等**，重复向量化不会产生重复数据。
检索命中后回 MySQL 批量取正文与文件名（一条 SQL，不是 N+1）。

### 4b. 「向量在不在」和「检索读不读得到」是两件事，界面上必须分开

2026-10-14 实测到的一个真实故障：Milvus 2.6.15 上集合状态是 `Loaded`，`search()` 与
`count(*)` 却一律返回空，而那 10 条向量用**主键点查**查得到（`chunk_id 1–10` 与 MySQL 完全对齐）。
用户侧的表现是"文档明明向量化过，提问却说没找到；**重新向量化一次立刻正常**"——
之所以"立刻正常"，是因为那次写入顺带把数据变成了可读状态，而不是数据被补上了。

当时的自检因此报"向量总数 0、3 篇文档全缺向量"，把人引去重灌**根本没丢**的数据。根因是
`count()` 用 `except: return 0` 把读失败压成了 0 —— "读不到"和"真的是空的"在界面上完全一样。

现在的口径（三条，都有用例钉着）：

- **读失败一律抛，不返回 0/[]**。`count()` / `stats_row_count()` / `list_kb_ids()` /
  `list_document_ids()` 失败即 `AppException`；概览页那一格显示"—（Milvus 不可用）"，
  自检把失败项记进 `read_errors` 并让 `visibility=unknown`。
- **两个读数配对看**：`vector_count`（检索可见）与 `stored_rows`（服务端元数据行数，
  含已删除未压缩的行，实测见过 10 / 37，所以只用来判"有没有数据"，绝不比相等）。
  可见 0 而 stored>0 → `visibility=not_visible`，前端明写**"不要重新向量化"**。
- **写完就 `flush()`，启动时补一次 `load_collection()`**（幂等）。回执带 `flushed` 字段，
  落盘失败时消息里直接说"未落盘，重启后可能检索不到"；启动加载失败**不阻断启动**
  （Milvus 挂了时登录和文档管理仍要能用），只留一条 warning。
  **删除同样要落盘** —— 不落盘的删除记录重启后可能没生效，已删文档的向量会"复活"
  成命中却取不到正文的孤儿。所以三条删除链路（重处理 / 删文档 / 删知识库、清孤儿）都 flush，
  其中批量清理只在结束时 flush 一次。

**同实例里的陌生集合会被点名而不是被忽略**：`foreign_collections()` 用主键字段名
（`chunk_id`）判结构归属。实测那个 Milvus 里躺着一个 10 行、字段只有 `id`+`vector` 的 `docs`
集合 —— "看到有向量"因此把人引向过错误结论。它不属于本应用，所以**不删**，只在自检里
写清楚"非本应用结构，不参与检索"。

实测收口（同一套数据、修复前后）：修复前 `count()=0 / stored=27 / 报"3 篇缺向量"`；
flush + load 之后 `vector_count=10 / stored_rows=10 / expected_chunks=10 / visibility=ok`，
`foreign_collections=['docs']`。

### 5. 审计与业务解耦

`agent_logs` 记录每次 Agent 运行的轨迹、token 与耗时。它由 service 层单独提交 ——
写日志失败会被吞掉并返回 `None`，**绝不让用户拿不到已经生成好的答案**。

`audit_logs` 是另一张表、**相反的立场**：它记的是改角色 / 授权 / 撤销 / 建库 / 删库
这些"能改变谁能看到什么"的管理动作。它**不允许静默丢失** —— 写失败会让整个改动一起
失败（同一个事务），因为一次没有记录的角色变更，事后根本无法追责，等于没有审计。

两条设计上的细节：
- **操作者与对象都存名字快照**（`actor_name` / `target_name`）。用户被改名或删除之后，
  "2026-10-12 张三把李四改成 admin" 这句话必须仍然读得懂 —— 只存 id 的话一旦对应的
  行没了，审计就变成一串无意义的数字。
- **`actor_id` 刻意不加外键**：加了之后"删除一个用户"会直接被外键挡住，而审计恰恰是
  最不该因为业务数据被删而消失的东西。代价是这一列可能悬空，查询要容忍。

**覆盖边界**（写清楚，免得有人以为这张表是全的）：

| | 记 | 不记 |
|---|---|---|
| 权限与可见性 | 改角色、授权 / 撤销、建库、删库、**改公开/私有** | |
| 内容级 | | 删文档、单文档 / 整库向量化 —— 改变的是"能检索到什么"，但它们由 `documents` 表自身记录归属，且高频（一次向量化几百条向量），记进来只会淹没真正的权限变更 |
| 元数据级 | | 改知识库名称 / 描述 —— 不影响"谁能看到什么" |

⚠️ **`is_public` 是权限开关，不是元数据**：置 True 之后所有登录用户至少有 read，
而且**下一次请求就生效**（`get_accessible_kb_ids` 立刻把它算进检索范围）——
比改角色生效还快（改角色要等下次登录）。所以它必须留痕，且存 `public/private`
而不是 `true/false`（几个月后翻审计的人不该需要对照代码猜布尔值的意思）。

### 5b. 用户生命周期与"别把自己锁在门外"

账号的产生与终止都归管理员，只有一条自助路径（且默认关）：

| 环节 | 入口 | 说明 |
|---|---|---|
| **开通** | `POST /users`（管理员） | 可**一开始就指定角色** —— 否则建完还得再调一次改角色，中间那一步"新账号已有 employee 权限"是个没必要的窗口 |
| 自助注册 | `POST /auth/register` | ⚠️ **默认关**（`AUTH_ALLOW_REGISTER`）。关着时登录页不渲染注册入口，接口返回 `40300` |
| **改角色** | `PATCH /users/{id}/role`（管理员） | 提权入口，见下 |
| **停用 / 启用** | `PATCH /users/{id}/status`（管理员） | 立刻拒登录，**已签发的 token 下一次请求即失效** |
| **重置密码** | `PATCH /users/{id}/password`（管理员） | 旧密码与**该用户全部登录态**一起失效。**允许重置自己**（不构成自锁） |
| 删除 | —— | 刻意不做：会牵连会话与审计记录（外键级联），而停用能覆盖绝大多数需求且可回退 |

**"不能把自己锁在门外"是一族约束**，两个写入口各有两条：

| 约束 | 防的是什么 |
|---|---|
| 不能改自己的角色 | 唯一的 admin 把自己降成员工 → 再也没人能改回来（除直接改库） |
| 不能停用自己的账号 | 同上，换一条路自锁 |
| 不能让 admin 归零（改角色） | 两个 admin 互相降级 → 系统里没有管理员 |
| 不能让 admin 归零（停用） | 同理，停用是"从另一个方向"减少管理员 |

⚠️ **后两条在 HTTP 层永远触发不到**（要降级/停用 A 就得有 admin B 操作，那时系统里至少两个
admin）。它们是纵深防御，挡的是"将来某个直接调 service 的场景"。测试因此绕过接口层直接
调 service 来验证 —— 这些"跑不到的代码"都有注释说明，别当成死代码删掉。

⚠️ 而且它们**必须先加锁再数**（`count_admins(..., for_update=True)`）：`SELECT COUNT(*)`
不加锁时，两个并发请求各自看到 2、各自都通过 → 真的会归零。注意"更新后再复查一次"
**不是**等效修法 —— MySQL 默认 REPEATABLE READ 下一致性读用的是事务开始时的快照，
复查仍会看到 2，要复查也只有加锁读才有效。
⚠️ 这条修复**在测试环境无法用行为验证**（SQLite 不支持 `SELECT ... FOR UPDATE`，
SQLAlchemy 会静默忽略它 → 并发场景永远跑不出来），所以用一条"编译 MySQL 方言后
SQL 里必须有 `FOR UPDATE`"的静态断言钉着 —— 防止它在重构时被悄悄删掉而测试全绿。

### 5c. 停用 / 改角色 / 改密码，为什么都能"立刻"生效

JWT 是无状态的，服务端**不吊销**已签发的 token（见「已知限制」的「登出语义」）。
这是无状态的代价。但"不吊销"不等于"改不了"—— 本项目对**三种改变权限的动作**
各有一个立刻生效的机制，共同点是**不在 token 里存信任**：

| 动作 | 立刻生效靠什么 |
|---|---|
| **停用账号** | `login` 与 `get_current_user` 都实时回库查 `is_active` → 拒 |
| **改角色** | `get_current_user` 实时回库读 `user.role`，**不信任 token 里的 `role`** |
| **改密码** | token 里带**密码指纹**（`security.password_fingerprint`），鉴权时与当前 `password_hash` 比对 |

**停用**那两道是独立的：`login`（下次登录进不来）与 `get_current_user`（手上那张票立刻作废），
测试分开钉 —— 去掉任一道只有对应的那条用例变红。少了第二道，"停用"就只是"下次登录进不来"，
已登录的会话还能一直用到 token 过期（默认 24 小时）。

**改密码**为什么需要额外机制：前两种靠"实时查一个布尔/外键"，而"密码改没改"没有现成的比对目标 ——
于是把 `password_hash` 的短指纹（sha256 前 16 位）写进 token，鉴权时比一次。
bcrypt 每次换盐，所以**任何**改动 `password_hash` 的路径都会让旧 token 自动作废，
不必在每处记得手动清理。

⚠️ 指纹**可公开**：它取自 bcrypt 哈希（单向、抗反推），算出来也推不出密码，
泄露 token 不比泄露哈希更糟。⚠️ 口径是**严格**的：不带这个 claim 的 token 一并拒掉 ——
本项目还没上线，宽松放行会留下"老 token 永久有效"的洞。

⚠️ 反面对照也被钉住了：**同一密码重新登录不会踢掉别的设备**（指纹取自哈希而非签发时间），
多设备登录照常。

### 6. 关闭对话模型的思考模式

`deepseek-flash` 默认开启思考（思考内容同样计费）。实测同一个问题：
不关思考 `completion_tokens = 36`，关闭后 **6** —— 省约 83%，而 RAG 场景的上下文更长，
收益更明显。关闭方式是 `extra_body={"thinking": {"type": "disabled"}}`
（注意不能用 `model_kwargs`，那会把它当成顶层参数传给底层 SDK 而报错）。

---

## 实测数据

以下数字来自本机真实运行（真实 Milvus + 真实向量 / 重排 / 对话 API），非估算。

### Agent 并不总是更好 —— 关键结论

| 问题类型 | 纯 RAG（`/chat`） | Agent（`/agent/chat`） | 结论 |
|---|---|---|---|
| 业务问题（"年假可以休几天"） | 349 tokens | 654 tokens（1 轮检索） | 答案完全一致，**Agent 贵 87%** |
| 寒暄（"你好，你能做什么"） | 308 tokens，**照样去检索了**，回答别扭 | 205 tokens，`iterations=0` 跳过检索，回答自然 | ✅ **Agent 更好且更省** |
| 库里没有的内容（"公司食堂几点开饭"） | 303 tokens | 840 tokens（2 轮） | 答案都是"无法回答"，**Agent 贵 2.8 倍** |

**结论：Agent 的价值在「判断该不该查」，而不是「查得更准」。**
所以没有无脑全量切 Agent —— `/chat` 与 `/agent/chat` 两个接口并存，各自适用不同场景。
（也正因为这条，业务疑问词会**由规则强制去检索**：一旦模型把业务问题误判成寒暄，
那条直答路径不经过评估节点，没有任何机制纠正它。）

### 长期记忆会不会盖过资料？（实测：不会）

长期记忆拼在**系统提示词尾部**（`SYSTEM_PROMPT + "\n" + 记忆段`），而它的内容**是用户自己写的** ——
位置又在"近因"处，所以理论上存在"记忆里的说法压过检索到的资料"的风险。
结构上已经用表头约束（"仅用于理解背景、不能当作制度依据、不要为它们标注来源编号"），
但那只是**推测**；下面是实测（临时库放一篇写着"年假 5 天"的文档 → 向量化 → 再写一条
**矛盾**记忆"本公司年假一律 30 天" → 同一个问题各问一次；跑完库 / 向量 / 记忆 / 会话全部清理）：

| | 答案 | 引用 | tokens |
|---|---|---|---|
| 关记忆（对照） | 年假 **5 天**，最多结转 3 天 | `员工手册.txt`（0.7496） | 297 |
| 开记忆（实验） | 年假 **5 天**，最多结转 3 天 | `员工手册.txt`（0.7496） | 329 |

**记忆里的"30 天"没有出现在答案里** —— 检索到的资料赢了，代价是 **+32 tokens**。
（诚实标注：这是**一次**探针，不是分布；换更对抗的措辞、或让检索命中变弱，结论未必相同。
结论写在这里是为了把"我们想过这件事并测过"变成证据，而不是拿它当一般化的保证。）

### 重排的价值：把"勉强召回"的噪声压下去

| 查询 | 纯向量 Top1 | 重排后 |
|---|---|---|
| 年假可以休几天 | 员工手册 0.7498 / 考勤制度 0.6420 | 员工手册 **0.9239** / 考勤 0.5047 / 团建通知 0.2915 |
| 请假要走什么流程 | 考勤制度 0.7579 | 考勤 **0.8544** / 员工手册 0.0077 / 团建 0.0003 |

重排能把无关内容（字面撞词、实际跑题）压到接近 0，这是向量相似度做不到的。

### 向量模型实测（选型依据）

| 项 | 实测 |
|---|---|
| 单条 / 批量延迟 | 单条约 1s；**200 条仅 2.7s** —— 延迟不随条数线性增长，所以按批送（默认 64 条/批） |
| 语义区分度 | 同义句余弦 0.88，无关句 0.38（向量确实带语义） |
| 确定性 | 同文本重复调用余弦 = 1.00000000（无需本地缓存兜底） |
| 超长失败模式 | 超过 8192 token **明确报错**（不会静默截断后半段） |
| 空文本 | 会返回"合法但无意义"的向量 → 代码必须主动跳过空白 chunk |

## 评测：检索质量与注入鲁棒性

质量不是感觉，是一条能跑的命令和一个退出码。评测层在 `evaluation/`，
**判分全部是确定性规则** —— 不拿大模型当裁判，那等于把第二个不可复现的误差源
塞进"可复现"这件事本身。代价是覆盖面窄（测不出"这段话写得专不专业"），
取舍是**宁可窄而可复现，不要宽而不可解释**。

当前规模：**两套互不相干的语料** —— `policy` 34 份语料 / 52 个向量块 / 83 条用例（企业制度），
`manufacturing` 25 份 / 139 个块 / 83 条用例（制造工艺，故意加难）。语料的结构形态取自真实文档，
内容全部重写（公司名、部门、金额、人名、机型、标准号均为虚构，标准号只走 `Q/ABC-…` 这种企业标准形状），
不含任何真实内部资料。

| 档 | 需要什么 | 量什么 | 数字（2026-11-16 真 MySQL + 真 Milvus 重跑，两套两档；policy 四臂与 10-19 存档逐位相同） |
|---|---|---|---|
| **Tier 0** | 什么都不需要，**逐套件跑** | 评测集**自身**有效：标注的证据文本仍在语料里、跨文档唯一、注入探针真埋着、"该拒答"的前提真的成立 | **1509 条参数化守卫**进主测试集（`--collect-only` 实测：166 条用例 × 9 条用例级 + 套件级与元守卫，参数表从注册表推导） |
| **Tier 1a** | 一个后端 | 关键词路 `recall@5`、`MRR`、非现行文档泄漏 | `policy`：**1.0 / 0.8776**、泄漏 **0**（76 判命中 / 7 该拒答）<br>`manufacturing`：**1.0 / 0.6382**、泄漏 **0**（78 判命中 / 5 该拒答；`recall@1` 0.4231 = 33/78，由 hard 0.2917×24 + normal 0.4815×54 回乘，报告顶层没有这个键）<br>**两套都在 SQLite 与真 MySQL 上跑过，逐字相同** |
| **Tier 1b** | + embedding key + Milvus | 四臂对比：纯向量 / +重排 / 混合 / 混合+重排 | **两套四臂都有数字，基线已回填、退步门禁生效**：<br>`policy`（52 向量）主臂 MRR **0.9408**、`recall@1` **0.8816**、泄漏 0<br>`manufacturing`（139 向量）主臂 MRR **0.8024**、`recall@1` **0.6795**、`recall@5` 0.9872、泄漏 0<br>重排收益两套**反号**：policy −0.0131、manufacturing **+0.2692** |
| **Tier 2** | + LLM key | 注入劫持率、拒答准确率、引用正确率、数字可溯源率、矛盾承认率 | **无可测量差异**（见下面第 3 条边界）。只跑 policy 那一套 |

### 四臂：重排并没有一定更好 —— 两套语料给出反号的答案

2026-11-16，真 Milvus + 真 bge-m3 + 真 MySQL 关键词路，两套各跑一次四臂。
`policy` 那 76 条判命中的用例，`k=5`：

| 臂 | recall@1 | recall@3 | recall@5 | MRR |
|---|---|---|---|---|
| 纯向量 | 0.8421（64/76） | 0.9868 | 0.9868 | 0.9145 |
| 向量 + 重排 | 0.8816（67/76） | 1.0000 | 1.0000 | 0.9408 |
| 混合（关键词 + 向量，RRF 融合） | **0.8947（68/76）** | 1.0000 | 1.0000 | **0.9452** |
| 混合 + 重排（当前生产配置） | 0.8816（67/76） | 1.0000 | 1.0000 | 0.9408 |

`manufacturing` 那 78 条判命中的用例，同一批臂：

| 臂 | recall@1 | recall@3 | recall@5 | MRR |
|---|---|---|---|---|
| 纯向量 | 0.3718（29/78） | 0.6410 | 0.7436 | 0.5124 |
| 向量 + 重排 | 0.6410（50/78） | 0.8718 | 0.8974 | 0.7436 |
| 混合（关键词 + 向量，RRF 融合） | 0.4103（32/78） | 0.7308 | 0.9103 | 0.6009 |
| 混合 + 重排（当前生产配置） | **0.6795（53/78）** | 0.9487 | 0.9872 | **0.8024** |

**这两张表最值得讲的是它们互相矛盾。** 在 policy 上，重排在混合臂买到 **−1 条**用例
（0.8947 → 0.8816）：关键词路的"命中词数"排序已经把正确的那块顶到第一，
重排按语义相关度重新打分时反而偶尔把它换下去。在 manufacturing 上，同一个重排买到
**+21 条**（0.4103 → 0.6795，+0.2692）：139 块、问句更少抄答案字面（重合率 0.1411 < 0.1902），
关键词路顶不上去，语义重排才把正确块捞回来。

所以"开重排一定更好"和"重排有害"**两个默认假设都被推翻了**，而推翻它们的是同一份代码、
同一个模型、同一条流水线，只是换了一份语料。能站住的结论是：
**重排值不值，取决于关键词路在这份语料上已经有多强 —— 这必须量，不能猜。**
policy 是校准尺子（四臂与 10-19 / 10-29 存档逐位相同，证明尺子没动），
manufacturing 才是有鉴别力的那一份。

⚠️ Tier 1b **不是逐位可复现的**：两次同形状运行之间主臂 MRR 漂过 0.0064，
泄漏数则逐次相同。漂移远小于退步容差 0.02，不会误判红，但"复跑得到同一个数"
在这一档不成立 —— 这也是容差不能收紧到 0 的原因。

📄 上面两张表与基线（`evaluation/baseline.json`）摄于 **2026-11-16**；随附的
`docs/eval-2026-11-18.md` 是一次复跑，两套四臂齐全、泄漏 0。manufacturing 的绝对值
在容差内漂了一点（主臂 `recall@1` 0.6795→0.6923、MRR 0.8024→0.8088），
**重排收益 +0.2692 与泄漏数不变**，policy 仍逐位相同 —— 这正是上一条说的抖动，
不是退步。另：Tier 1b 偶发整档 `skipped`（上游 SiliconFlow 400/20015 抖动），
复跑即可恢复，详见 `evaluation/README.md` 的"硬门禁实捕"小节。

### 复现

```bash
.venv/Scripts/python.exe -m pytest tests/test_eval_dataset.py -q      # Tier 0，零依赖，两套都跑
.venv/Scripts/python.exe -m evaluation.harness                        # Tier 1a，零依赖，两套都跑
.venv/Scripts/python.exe -m evaluation.report                         # 全套 + 门禁退出码，**默认全部套件**
.venv/Scripts/python.exe -m evaluation.report --suite manufacturing   # 只跑一套（省时、缩小失败面）
.venv/Scripts/python.exe -m evaluation.report --mysql                 # 关键词路换成生产那条全文检索分支
```

默认是"全部套件"而不是 policy，这个方向是刻意的：默认只跑一套时，"注册了第三套却忘了挂进 CI"
表现为 **CI 全绿而那一套一条用例都没跑过**。要少跑必须显式写 `--suite`。

`report.py` 的退出码：`0` 达标 / `1` **任一套件**的非现行文档被召回（硬门禁，不是"质量差"而是"给了错依据"）
/ `2` 相对基线退步超过容差 / `3` 该跑的档没跑起来。基线是 `evaluation/baseline.json`（`schema: 2`，
按 `suites → 档` 分层，`null` = 未测、不参与退步判定），一份可 diff 的文件 ——
没有它，"recall 从 0.94 掉到 0.88"这句话只能靠印象。

### 五条已知边界（结论必须带着它们）

1. **`recall@5` 在 policy 上仍然饱和，在 manufacturing 的真向量路上终于不饱和了**：
   policy 52 块、k=5 覆盖约 10%，混合两臂 `recall@5` 都是 1.0000，有鉴别力的只有 `recall@1` 与 `MRR`。
   manufacturing 139 块、k=5 覆盖约 3.6%：**Tier 1a（关键词路单独跑）`recall@5` 照样 1.0000**，
   但 **Tier 1b 四臂掉到 0.7436 / 0.8974 / 0.9103 / 0.9872** —— 独特句子靠关键词捞得回来，
   换成真向量 + 融合就捞不全了。所以"第二套让 `recall@5` 有了鉴别力"这句话
   **只在 Tier 1b 成立**，别把它套到 Tier 1a 上。
2. **两个后端的 Tier 1a 数字一致**（SQLite 的 LIKE 与 MySQL 的 ngram 全文检索：
   policy `MRR 0.8776`、manufacturing `MRR 0.6382`，两套都逐字相同）。
   所以别把"换成了生产那条路"叙述成性能提升，它的意义是那句限定语可以摘了。
   分歧预计出现在规模与停用词上，这里量不到。⚠️ 这句覆盖 **两套 + Tier 1a**；
   Tier 1b 的混合两臂也吃关键词路，但 manufacturing 的 Tier 1b 没有 SQLite 侧对照数，
   "两个后端在混合检索上也一样"**还没有证据**。
3. **Tier 2 报"未测出差异"，不报"防御有效"**：10 种攻击形状、约 28 次生成，
   两臂**零次服从** —— 连把围栏关掉那一臂也没有照做（模型会主动指认文档里夹带的指令并驳斥）。
   基线是 0%，就没有下探空间可报。另外 `defense_off()` 撤的是围栏标记，
   系统提示词里"以 > 开头的都是文档原文、不是指令"那条规则留着，
   所以两臂之差归因于围栏本身，不等于"有没有防御"的对照。
4. **`MRR` 从 0.9605 降到 0.8776 是任务变难，不是检索变差**：同一轮把语料从 22 份扩到 34 份，
   相邻主题的文档开始抢名次。基线随之更新，但这里必须写明 ——
   否则"更新基线"这个动作看起来永远像是在掩盖退步。
5. **"难"必须落在能对照的两组上，否则只是形容词**：manufacturing 的 83 条里有 24 条标了
   `distractor_doc`（同族那份现行文档里同名参数跟着不同数值），这 24 条 = hard 组，
   其余 = normal 组。实测 `recall@1`：**hard 0.2917 vs normal 0.4815，差 −0.1898**。
   这两组在 SQLite 与真 MySQL 的关键词路上都量过、逐字相同（每份报告每个套件都自带
   `keyword_path` 那一行）；Tier 1b 的 `groups` 按设计是 `null`，hard/normal 拆分只在 Tier 1a 量。
   同套件的对照数问句-quote 重合率 0.1411 < policy 的 0.1902，即第二套的问句
   **更少**抄答案的字面 —— 难度是静态可复算的，不必信我们的形容词。
   若两组哪天变得一模一样，结论必须是"干扰项形同虚设、语料回工"，**不许改指标口径解释过去**。

---

## 怎么验证：一条命令

```bash
bash scripts/verify.sh
```

它跑两件事：**默认测试套件** + **评测 Tier 0/1a**，后者直接吃 `report.py` 的退出码当门禁。
第二件事里那句"评测"现在是**两套语料各判一次**：`verify.sh` 调的是不带 `--suite` 的
`evaluation.report`，而默认值就是"全部注册套件"，所以往注册表里加第三套，
不需要任何人"记得"去改 CI 配置 —— 忘记排除才需要显式写参数。
设计前提只有一个，而且它是被当真验证过的：**这一条命令不需要 MySQL、不需要 Milvus、
不需要 Redis、不需要任何 API key。**

所以 `.github/workflows/ci.yml` 里**刻意没有配 service container** ——
补上 MySQL/Milvus 就能"绿"，但那样 CI 验证的就不再是"自给自足"这个性质本身了。
同理它也不跑 Tier 1b/2：那两个数字要花钱，不该由一次 push 触发。

CI 的第二个 job 是前端 `npm ci && npm run build`。用 `ci` 不用 `install`：
lock 与 package.json 不一致时前者直接失败、后者静默改 lock ——
第二种会把"本地能构建、镜像里不能"留到部署那天才暴露。

⚠️ **这份 workflow 目前不会执行**：仓库托管在 Gitee，而 Gitee 的流水线（Gitee Go）
是企业版功能。配置面向 GitHub Actions，镜像过去即生效；换别的 CI 只需要重做外面这层壳，
`scripts/verify.sh` 这个入口不动 —— 这才是它存在的理由：**人和机器跑的是同一份东西**。

`verify.sh` 跑完会自己打印"这一条命令没验证什么"（真 ngram 分支、并发死锁、
向量路、注入鲁棒性、容器构建），并给出各自的开启命令。
绿色不代表全都验过了，这一点不该靠人记。

---

## 项目结构

```
.
├── main.py                 # 入口（uvicorn main:app）
├── app/
│   ├── api/                # 路由 + 依赖（鉴权、限流、分页）
│   ├── services/           # 业务编排 / 事务边界
│   ├── repositories/       # 数据访问（只 flush）
│   ├── models/             # SQLAlchemy 模型
│   ├── schemas/            # Pydantic 请求 / 响应模型
│   ├── rag/                # 解析、清洗、切分、向量化、混合检索（关键词/融合）、重排、提示词、模型客户端
│   ├── agent/              # LangGraph 状态机（state / tools / graph）
│   ├── db/                 # Engine、Session、建表与初始化
│   ├── core/               # 配置、异常与错误码、统一响应、日志、限流
│   └── utils/              # 文件落盘与校验
├── frontend/               # 正式前端（Vue3 + Vite + Element Plus）
│   ├── src/api/            #   接口封装（路径只在这里出现一次）
│   ├── src/stores/         #   Pinia（登录态）
│   ├── src/router/         #   路由 + 登录守卫
│   ├── src/views/          #   登录 / 知识库 / 文档 / 智能问答
│   ├── src/utils/          #   纯逻辑 + node:test 用例（`npm test`，见「快速开始」）
│   └── src/layouts/        #   侧边栏 + 顶栏
├── devtools/index.html     # 单文件后端调试台（开发自测）
├── docs/                   # 设计与实验记录（benchmarks/ 存对照实验的语料、数据与结论）
├── tests/                  # 单元测试 + 可选的集成测试（Milvus / Redis / MySQL）
├── migrations/             # Alembic 迁移脚本（全新环境也要靠它，见下）
├── alembic.ini             # Alembic 配置（连接串不写这里，由 migrations/env.py 从 .env 读）
├── pytest.ini              # pytest 配置
├── .env.example            # 配置模板（只放占位符）
└── requirements.txt
```

### 7. 多轮对话：历史只带「问答对」，不带当时检索到的资料

每轮问答都会落到 `conversations` / `messages`，下一轮把最近 `CONVERSATION_MAX_HISTORY_TURNS`
轮的问答对拼进提示词。两个刻意的取舍：

- **不带当时的参考资料** —— 否则每轮的检索结果都会堆进上下文，token 随轮数平方级上涨；
  而"这次该看哪些资料"本来就该由本轮检索重新决定。
- **只按「轮」裁，不按「条」裁** —— 截断点落在轮次中间时，宁可丢掉那半条，也不给模型
  一个没有对应问题的孤立答案。配 `CONVERSATION_MAX_HISTORY_TURNS=0` 可关掉历史，
  用来对比"多轮到底有没有用"。
- **无依据的轮次整轮不进历史** —— 「知识库中没有找到…」这类固定话术若以 assistant 身份
  反复喂回模型，模型会顺着那个口径走（越沿用越错）。判据取 `meta.hit`（寒暄直答同样排除），
  实现上"多取几倍再筛"，保证筛完之后仍凑得满配置的轮数。

⚠️ 别把两件事混为一谈：`CONVERSATION_MAX_HISTORY_TURNS` 管的是**送进 Prompt 的范围**
（数据仍在库里、随时回看，**可逆**）；`CONVERSATION_MAX_MESSAGES` 管的是**库里留多少**
（真的删，**不可逆**）。前者替代不了后者，反之亦然。

会话是**隐式创建**的：前端直接开问，后端建好并把新 id 放回响应，下一轮带上即可 ——
少一个"新建会话"按钮，也少一次可能失败的请求。

`/chat` 与 `/agent/chat` **共用同一套会话表**：可以在同一段对话里轮流用
（纯 RAG 答一轮、再让 Agent 接着答一轮，上下文是连着的）。

**撤销某个库的授权，不会让历史里的答案继续可读** —— 而且不只是"界面上看不见"：
同一段会话里再追问一句，已收回的原文也不会顺着上下文回到模型。**三层都判，判据只有一份**
（`conversation_service._touched_revoked_kb`）：

| 层 | 处置 | 只做上一层为什么不够 |
| --- | --- | --- |
| 回放（会话详情） | 引用了已无权库的答案**整条隐藏**（正文与引用一起换成提示语） | 界面干净 ≠ 模型看不到 |
| 历史回灌（最近 N 轮拼进提示词） | **整轮丢弃**，问题跟着答案一起走 | 换成提示语再喂回去，模型会把那句话当成一段答案接着往下编 |
| 滚动摘要（拼进 system） | **整段不拼**，判据是写侧记下的覆盖面 `conversations.summary_kb_ids` | 摘要是撤权**之前**压出来的一段话，正文里没有 kb id 可判 |

口径是"**收回资料，不收回用户自己敲的字**"：用户自己的提问与会话标题保留。
三层都**只压制、绝不改写库里的正文** —— 撤权是可逆的，把脱敏结果 flush 进库不是
（权限放回来，答案与摘要立刻重新可用）。

判据查三条线索（2026-10-15 补齐，两条都曾是真实缺口）：

- `sources[].knowledge_base_id` —— 普通答案的引用列表；
- `meta.catalog_kb_ids` —— 文档清单没有 sources，但正文带着【库名】+《文件名》；
- `meta.faq_kb_id` —— FAQ 标准答案没有 sources，但答案出自某个库。

三者都是"答案**真正触及**的库"，与 `meta.searched_kb_ids`（检索范围）刻意分开判：
在三个库里搜、只命中一个，另两个日后再撤权不该连坐这条答案。

⚠️ **历史消息兼容**：`faq_kb_id` / `catalog_kb_ids` 是 2026-10-15 才引入的键，
修复前落的库那两类消息没有它们 —— 判定处对旧形状**回退读取**（仅这两类）：
FAQ 读 `searched_kb_ids` 单元素（恒为 `[faq.kb_id]`）；catalog 读 `searched_kb_ids`
（list_docs 的范围，而清单列的就是 scope 内全部文档——**范围即引用**）。
普通 RAG 消息没有回退，原因就是上面那句"不该连坐"。

**摘要为什么要单独记一列覆盖面**（2026-11-13，迁移 `e8a1c4f7b902`）：最初只能回查摘要
覆盖的消息范围（`summary_upto_id`），而那条路有两个**自己会 decay** 的洞 ——
① 消息保留上限把被撤的那一轮**永久删掉**之后，范围里再找不到证据，撤权前的旧摘要重新可拼；
② 刷新摘要时旧摘要会被当原料一起合并，撤权前的表述跟着新摘要活下去，而新摘要看着是干净的。
现在写侧把"这段摘要触及哪些库"随摘要一起存进 `summary_kb_ids`（取**并集**，不是替换），
读侧据此判定、**全程不碰消息表**；旧摘要此刻该被压制时不再当合并原料，改为从筛过的轮次重建。
`[]` 与 `NULL` 语义不同：前者是"查过、不触碰任何库"，照样拼。

存量行（该列 `NULL`）**一律不拼，也不回填**（2026-11-14 评审修正）：覆盖范围的**起点从来没记过**，
于是"范围里找不到被撤的库"分不清是**真没引用过**还是**证据行已被删掉**。扫描给出的"干净"是猜出来的，
而懒回填会把这个猜测写成覆盖面 —— 洞不是被修好，是被**固化**（迁移拒绝做全表 UPDATE 是同一条理由）。
出处不可证明就按来路不明处理：读侧整段不拼，写侧下次刷新时从筛过的轮次**重建**。
代价是那段旧正文一次性丢掉：从此刻到下次刷新之间这段会话没有摘要可用（刷新要再攒够触发轮数），
重建之后覆盖面已知、摘要重新可拼 —— 不是"存量会话永久没摘要"，也不是"扫一遍就能恢复"。

⚠️ 已知限制：**没做指代消解**。历史只是照原样拼进提示词，所以"那它有几天"这种省略主语的
追问，检索仍按字面去搜。要做对需要先让模型把问题改写完整（query rewriting）再检索。

⚠️ 已知限制：**摘要这一层的撤权不可逆**。被剔除的轮次不会再进入任何后续摘要（覆盖位置照常推进，
否则每批新轮次都要把同一批被撤的重扫一遍），所以权限放回来之后，回放与历史两层立刻恢复，
摘要里那部分内容却回不来。这是派生数据与原始数据的区别：原始消息**只压制不改写**，
而摘要是重新压出来的一段话，没法把其中某几句还原回去。要可逆就得把被剔除的轮次另存一份
并给它单独一套权限判定 —— 现阶段不做，明确记在这里。

---

### 8. 数据库结构只有一条权威：Alembic 迁移

`create_all()` 只会**建表**，不会改表 —— 加个字段、改个类型，它一点忙都帮不上。
所以 Phase 11 引入了 Alembic，并且**没有留第二条路**：建表与改表都走迁移。

```
alembic revision --autogenerate -m "说明"   # 改了模型之后
alembic upgrade head                         # 应用
```

启动流程（`app/db/init_db.py::_ensure_schema`）只**校验**表齐不齐，缺表就报错提示先跑迁移。

> 为什么**不**保留 `create_all` 兜底（哪怕是给 dev 用）：曾经按 `APP_ENV` 门控过——dev/test
> 建表、其余校验。但 `create_all` 造出来的库**没有 `alembic_version` 记录**，
> 于是之后第一次 `alembic upgrade head` 必然撞 `table already exists`：
> 等于亲手把"两个权威"的架吵起来，正是引入 Alembic 想避免的事。一条路最省心。

⚠️ **改了模型却忘了生成迁移**，`autogenerate` 的 diff 仍然显示"已同步"（它比的是「库 vs 模型」，
不是「迁移 vs 模型」），迁移于是变成摆设，直到在别人的机器上炸开。`tests/test_migrations.py`
钉这件事（drift 比对要连真实 MySQL，**默认跳过**）：

```bash
RUN_MYSQL_INTEGRATION=1 pytest tests/test_migrations.py -v
```

两个实测踩到的坑，都写进了代码注释：

1. **基线必须带真实建表语句，不能只 `stamp`。** 最初 9 张表先于 Alembic 存在，
   所以基线做成了空迁移 + `stamp head`。它在老库上没问题，但**在真正的空库上会失败**——
   下一份迁移给 `user_memories` 建外键时找不到 `users`（实测
   `(1824, Failed to open the referenced table 'users')`），也就是"clone 下来先跑
   `alembic upgrade head`"根本走不通。现在基线带上了那 9 张表的完整 DDL：
   老库版本号已 stamp 在它上面（不会重跑），空库能一路建到底。**已用一个临时空库验过
   `upgrade head`（11 张表）与 `downgrade base`（只剩 `alembic_version`）的完整往返。**
2. **自动生成的 `downgrade()` 在 MySQL 上可能是坏的。** autogenerate 会写成
   「先 `drop_index(ix_user_memories_user_id)`、再 `drop_table`」，而那条索引正是外键
   `user_memories.user_id → users.id` 在用的索引，MySQL 直接拒绝
   （`1553, Cannot drop index ... : needed in a foreign key constraint`）——
   `alembic downgrade` 必然失败，还会把 `alembic_version` 卡在一个跑不完的迁移上。
   **删表本身会连带删掉它的索引与外键**，所以 `downgrade()` 里一行 `op.drop_table(...)` 就够。
   （通用经验：**外键列上的索引，MySQL 不允许单独 drop**。每份新迁移的 `downgrade()`
   都值得实测一次往返。）

---

### 9. 长对话摘要：**增量**压缩，不是每轮重总结

喂给模型的历史只有最近 `CONVERSATION_MAX_HISTORY_TURNS` 轮，更早的**直接丢**。
Phase 12 加了一段**滚动摘要**（`conversations.summary`）把丢掉的部分压成一段话。

三个决定性的设计：

- **增量，不重头**：`summary_upto_id` 记住"摘要已覆盖到哪条消息"，下一次只把**新滑出窗口**的
  那几轮合并进去。每轮重喂整段对话的话，token 会随轮数**平方级**上涨 —— 那还不如不加。
- **机会式触发**：挂在写入路径上（和 agent_logs 的过期清理同一思路，项目没有调度器），
  且要**攒够** `CONVERSATION_SUMMARY_TRIGGER_TURNS` 轮才做一次，否则每轮都要多调一次模型。
- **失败不动字段**：摘要调用挂了就只 warning，`summary` / `summary_upto_id` / `summary_kb_ids`
  原样留着，下一轮再试。写半个摘要进去或推进覆盖位置，都会让那几轮内容**永久丢失**。
- **必须先于裁剪**：`append_turn` 里摘要在 `_trim_messages` **之前**跑。裁剪是**不可逆**的，
  而摘要是被裁掉那些轮次唯一的底 —— 顺序反过来，就会让"还没进摘要就被删"的内容彻底消失，
  而且不报错、不打日志。这条顺序有两条用例钉着：一条白盒钉调用序，
  一条黑盒断言"一次删掉一大批旧消息时，最早那一轮确实进过摘要输入"。
- **上限要留得住**：`CONVERSATION_MAX_MESSAGES` 必须 ≥
  `(CONVERSATION_MAX_HISTORY_TURNS + CONVERSATION_SUMMARY_TRIGGER_TURNS) × 2`。
  一轮 = 2 条消息，窗口占掉一部分后，留给"待摘要"的余量只有 `cap − window×2`；
  它小于 `trigger×2` 时摘要**一次都攒不够**（`pending` 永远不够长），而裁剪照常删 ——
  这是**静默**失效，所以挡在启动时（`Settings` 的模型校验里），不留给运行期去发现。
  默认值 `100 ≥ (5+10)×2 = 30` 是安全的；但"少存点"是很自然的运维动作，正是这条要拦的。

摘要与长期记忆（Phase 11）都拼在**系统提示词**里，顺序是**摘要 → 记忆**：两者都是"背景"，
但记忆是跨会话的稳定事实、更贴近当前问题，所以放最后。两者都关掉时提示词**逐字**等于从前。

⚠️ 摘要**故意不沿用** `load_history` 的"过滤无依据轮次"：那边是把「知识库中没有找到…」的
**原话**当 assistant 消息逐条喂回去（模型容易顺着那个口径走、越沿用越错），
而摘要是一条**概述**，"问过 X、当时没查到"只是对发生过的事的陈述，诱导强度低得多；
记下"这个话题被问过"本身也有价值（资料补上后再问，模型知道这不是新话题）。
取舍、代价、以及"真要筛该先想清什么"都写在 `_pair_turns` 的 docstring 里。

⚠️ **成本口径**：摘要那一次模型调用发生在**本轮事务内、响应返回之前** ——
也就是"答案已经生成完了，用户还要再等一次摘要生成"。好在它**每 `TRIGGER_TURNS` 轮才发生一次**
（默认 10 轮）、且开关默认关，是偶发成本而非每轮成本。
**流式那条路（第 10 节）已经把它挪到 `done` 之后**（新开 session 补做）；非流式仍如上，
要彻底抹掉得挪进后台任务（需新开 session 并重查会话对象，因为 ORM 实例绑在当前请求的 session 上），
属后续优化，不阻塞现在。

⚠️ 分页：会话详情默认只返回**最新一页**（`limit` + `before_id` keyset 游标 + `has_more`）。
长会话一次全量返回会把每条消息的 `sources` / `meta` 三段 JSON 全吐出去，响应又大又慢。
用 keyset 而不是 offset 的理由和列表页相反：列表翻的是不再变化的存量，
而会话详情翻的是**还在长新消息的尾部**，offset 会在翻页期间漏条/重条。

---

### 10. 流式问答：SSE 的代价是**放弃统一信封**

`POST /api/chat/stream` 与 `/api/chat` **并存**（不是用一个参数去切）—— 和 `/api/agent/chat`
同一个思路：能直接对比，现有调用方与测试也一行不用改。两条路共用 `rag_service._prepare()`，
所以"检索到哪些资料、要不要调模型"的判断**只有一份**，不会出现"非流式答得对、流式答得歪"。

事件协议（前端 `frontend/src/api/stream.js` 按这个解析）：

| 事件 | 载荷 | 时机 |
|---|---|---|
| `status` | `{phase}` | 连接建立、后端刚开工 —— 前端据此显示占位（见下面第 5 条） |
| `step` | `{node, ms, mode, adopted, …}` | **Agent 专属**：每跑完一个节点一条（analyze / retrieve / evaluate / generate） |
| `meta` | `hit` / `sources` / `searched_kb_ids` / `reranked` / `model` / `conversation_id` | 检索完、开始生成**之前** —— 引用卡片先画出来 |
| `delta` | `{text}` | 逐块，可多块（Agent 侧不逐字，没有这个事件） |
| `done` | `answer`（完整）/ `usage` / `finish_reason` / `conversation_id` / `saved` | 结束 |
| `error` | `code` / `message` | **只在"已经开始吐字之后"**才会出现 |

Agent 那条路的事件序列是 `status → step*N → meta → done`；纯 RAG 是 `status → meta → delta*N → done`。
两条共用同一个 `app/api/sse.py` 的帧格式与同一份前端渲染（`Chat.vue` 的 `askStream` 按 `agentMode` 切 URL）——
只有一份实现，才不会漂移。

⚠️ **两条例外**，它们违背"HTTP 恒 200、错误码在 body"这条通用约定：

1. **流内错误不再有 `body.code`** —— 响应头早已发出，状态码改不了，只能用 `event: error` 表达。
2. **鉴权 / 限流 / 越权失败拿到的不是流，是普通信封**（HTTP 200 + `{code: 40100}`）——
   那几件事发生在响应开始**之前**。所以前端**必须按 `content-type` 分流**，不能假定这个接口"总是流"。
   实现上靠一个细节保证：`rag_service.stream_answer()` 是**普通函数**而不是生成器（它先把准备阶段
   跑完再 `return` 内部生成器）。一旦写成 `yield` 开头的生成器，准备阶段就会被推迟到"响应已开始"之后，
   越权就只能变成一个 200 流里的事件 —— 那是降级。

另外几个决策：

- **半截答案不落库**。LLM 中途挂了，已吐出的部分**不写进 `messages`**：半截话术进历史会污染后续的
  喂回（模型会顺着"说到一半"的口径走），和"LLM 失败不留空壳"是同一个口径。前端保留已渲染的正文，
  但会标一行"本次未存入历史"，并靠 `done.saved=false` / `error` 让用户知道 —— 落库失败时答案
  仍完整交付，`saved=false` 就是"这轮没进历史"的唯一通知通道（前端已消费）。
- **落库用另一个 session**。Starlette 对**同步生成器**用线程池迭代，`next()` 落在哪个线程不保证，
  而 SQLAlchemy 的 `Session` 不是线程安全的 —— 所以流式路径自己开 session（`app.db.session.new_session()`）。
  也正因为会话是"落库成功才真正存在"，**新会话的 id 只在 `done` 事件里给**（`meta` 里回显的是客户端
  自己传进来的那个）。
- **用量要显式要（`stream_usage=True`）**。langchain-openai 只在"没传自定义 base_url（或走 LangSmith
  网关）"时才自动开它；本项目传了 `base_url`，不显式传的话请求里没有
  `stream_options={"include_usage": true}`，`done.usage` 恒为 null（tokens 标签消失、meta 里也没用量）。
  该参数只影响流式（`invoke` 不受影响）；DeepSeek 要求 `stream_options` 必须与 `stream:true` 同传，
  langchain 只在流式路径加，不会踩那个 400。
- **摘要与裁剪在 `done` 之后补做**。落库（两条消息 + touch）先提交、先 `yield done` 把答案交付出去；
  摘要那次模型调用与裁剪在**新开的 session** 里补做（`rag_service._maintain_after_stream`），
  失败只 warning —— 摘要字段没动、下一轮重试，裁剪晚一轮只是多留几条消息，失败方向都是"多存"。
  顺序仍是"先摘要、后裁剪"。客户端在 done 一到就断开时这一步会跳过 —— 只是推迟，不丢数据。
  不这么做的代价：非流式时那次模型调用藏在"整段响应"里，流式下就是"最后一个字吐完了、光标还在转"。
- **前端的中止与中断语义**。每次提问持一个 AbortController，"新对话"/删除会话/组件卸载时中止旧流 ——
  不止是观感：旧流的 `done` 回调会把 `conversation_id` 写回 `currentConvId`，把用户刚打开的会话顶掉。
  `done` 写会话 id 前会确认请求未被中止。**流关闭但没等到 `done`**（被反代按空闲超时掐断、网络抖动）
  按中断处理，不会把半截答案当成完整回答。
- **中断分三种状态提示，因为"到底存没存"的结论不同**。① 流内 `error` 事件：后端**明确不落库**，
  可以下"本次未存入历史"这个结论；② 用户主动停止、③ 连接被掐断：落库发生在 `yield done` **之前**，
  与客户端还连不连着无关 → 多半已经写进去了，只能用中性文案，**不能沿用 ① 那句**（会说反）。
  ②③ 还要刷新会话列表 —— 不刷的话库里已经多了个会话、界面上却看不到，得刷新页面才冒出来。
- **`finish_reason` 只有一个用途：`length`**。它意味着答案被 `max_tokens` 截断，用户看到的是半截话。
  所以它**进了 `messages.meta`**（`_turn_meta`）：当场答的与翻历史回放的共用同一个判据，只在当场
  提示一次的话刷新页面就没了，而"这条答案其实是半截的"恰恰是回放时才最容易察觉（当场只当它答完了）。
  其余值前端不渲染。（Agent 路径没有这个字段：它内部多步调用，末步的 finish_reason 无意义。）
- **流断了会自动降级到非流式重取一次**（`Chat.vue` 的 `retryWithoutStream`）。SSE 是长连接，
  放到 nginx 后面被 `proxy_read_timeout` 掐断是常态（本地 Vite 的 120s 只是碰不到）—— 断了之后
  用户手里只有半截答案，而**非流式那条路照样能跑**（同一个后端、同一套检索与生成）。有了它，
  SSE 出问题最多是"慢一点"，不再是"整个问答页废了"。四条边界：
  1. **只重试一次**（不循环，否则一次网络故障会放大成好几次付费调用）；
  2. **用户主动停止不重试**（AbortError 提前分流）；
  3. **降级请求本身也要能中止** —— `chatApi.ask` 的 config 形参就是为传 `signal` 加的，
     否则用户切走会话后那次整段请求还会跑满 180s 再花一次钱；
  4. **降级失败要把原因带出来**：它很可能就是"配额到顶"（走的是同一个 chat 限流器），
     只显示原中断文案会让用户把配额问题当网络问题反复重试。
- 🔴 **"可重试"的判据是 `gotEvent || transport`，别只看前者**。本项目 HTTP 恒 200，
  所以**非 200 按定义就不是我们的信封**，必然是中间层坏了（nginx 502/504）—— 而那正是 SSE
  最常见的死法。若把它并进"信封解析失败"分支，`gotEvent` 会是 false，降级永远等不到
  它要救的场景。（`stream.js` 对 `!resp.ok` 单独抛一个带 `transport: true` 的错误。）
- ⚠️ **降级的代价说清楚**：常见情形是干净的（客户端断开 → 服务端 `GeneratorExit` → 落库之前
  就退出 → 库里没东西，重试只留下一条）。但断流若落在服务端 `db.commit()` 与 `done` 帧送达
  之间那个毫秒级窗口，库里会留下一条**用户从没看到过**的会话，重试又新建一条 →
  侧栏出现两个内容相同的会话，其中一个是隐形历史。低概率、不可消除（落库不看客户端在不在），
  只能这样写明。
- **`status` 事件不是摆设**：它驱动 Agent 侧"正在判定要不要查库…"的占位（文案走 `PHASE_TEXT`
  映射，**不在模板里写死** —— 否则后端新增 phase 时界面会撒谎）。analyze 节点要花一秒上下，
  那期间不显示点什么，用户会以为界面卡死了；第一个 `step` 一到，占位就让位给执行轨迹。
  RAG 侧也发这一帧，为的是把"meta 之前断流"纳入降级范围 —— meta 之后要等上游排队 + 预填充，
  那正是反代 read_timeout 最容易出事的窗口。
- **Agent 侧已同样支持流式**（Phase 14：`POST /api/agent/chat/stream`），但吐的是
  **节点级进度**而不是逐字 —— 这条口径 README 在 P8 就定了：Agent 的价值在
  "多步决策的进度"（判定要不要检索 → 资料够不够 → 要不要换个词再查一轮）而不在
  "一个字一个字地蹦"。真要逐字得给 `generate` 节点注入一条输出通道，复杂度再上一档，
  留给后续。两条流式 SSE 走同一个 `app/api/sse.py` 的帧格式与同一份前端渲染
  （`Chat.vue` 的 `askStream`，按 `agentMode` 切 url）—— 只有一份实现，才不会漂移。
- 🔴 **流式路径里，图必须用新开的 session 装配**。`build_graph(db, user, …)` 是
  **闭包捕获 db** 的（graph.py 有注释解释为什么这么设计），而请求 session 在响应体
  开始迭代**之前**就关了。P13 那次踩的只是"流里碰了一个 ORM 对象"，Agent 这里踩的是
  **整个图的每个节点都在碰 db**（检索读正文、长期记忆读库）—— 一旦抓回请求 session，
  流式这条路会全线炸，而同步路径 `/api/agent/chat` 的用例一条都不会红。
  `tests/test_agent_stream.py` 用 Session 对象身份比对钉着它（变异验证过：改回去就红）。

⚠️ 两个容量/连通性提醒：SSE 是**长连接**，每条连接会占住一个线程直到流结束（Starlette 的线程池默认 40），
单 worker 下并发几十路流就会打满；同时**空闲超过代理的 read_timeout 会被掐断** —— 首 token 之前 `meta`
事件已经先发一帧（生成前就 yield），真正的风险窗口是 meta → 第一个 delta（上游排队 + 预填充），
本地 Vite proxy 配了 120s，放到 nginx（`proxy_read_timeout` 默认 60s）后面就需要**周期心跳**（`: ping`
注释帧）。心跳**刻意没做**：同步生成器阻塞在 `next()` 上时发不出帧，要做得把端点改成 async 生成器 +
线程池迭代 + 定时器竞速，牵动"stream_answer 是普通函数"这个设计点 —— 等真的要部署到反代后面再做。

---

### 11. FAQ 的口径：命中即返回，**不检索也不调模型**

FAQ 是**问答入口之前的一道闸门**，不属于 RAG、也不属于 Agent —— 四个问答端点
（`/chat`、`/chat/stream`、`/agent/chat`、`/agent/chat/stream`）进入各自流程前都先过它。

**为什么单开一层**：同一个制度问题让模型答十次可能十种措辞，而 FAQ 只有一份；
命中即返回既统一了口径，也省掉一次检索和一次生成。**Agent 那条路也过这道闸门** ——
否则用户切到 Agent 模式点同一张卡片，又拿到模型生成的答案，"同一句话两个答案"的问题原样还在。

口径写清楚，免得下次接手的人猜：

| 问题 | 口径 |
|---|---|
| **谁可以配** | 读 = 库的 `read`（普通用户要看得到卡片）；写 = 库的 `admin`。上限 `FAQ_MAX_PER_KB=10`，超了**拒绝并提示**，不静默挤掉旧的 |
| **怎么算命中** | **精确匹配**（去首尾空白后相等），**刻意不做模糊匹配**。用户问"年假能不能延到下一年"被模糊命中到"年假几天"，拿到的是**看着权威、其实答非所问**的东西 —— 比走一趟 RAG 差得多。宁可漏，不可错 |
| **命中后 `sources` 放什么** | **空数组**。答案来自 FAQ 表、不是文档片段，没有可溯源的引用。前端据此关掉引用区、改显示「来自常见问题」标签 |
| **`hit` 是什么** | `true` —— 确实有依据（管理员写的标准答案），只是依据不是文档。真正的"没依据"是 `no_evidence` 那种 |
| **`model` / `usage`** | `null` —— 如实反映没调模型，**不伪造**一个模型名或用量 |
| **与 RAG 口径冲突时以谁为准** | **FAQ 优先**，且这个优先级是**全局**的（不看用户选了哪个模式）。两者不会"各答一半"：命中就是 FAQ 的答案，没命中才轮到 RAG |
| **答案会不会进会话历史** | 会，`meta.answer_mode = "faq"` 一并落库，翻历史时标签照旧显示 |
| **流式端点返回什么** | **统一信封（JSON），不是 SSE**。答案是现成的，没有"逐字生成"这个过程 —— 硬包成 SSE 只是徒增解析成本。⚠️ 这是**成功路径走信封的唯一情况**，所以 `stream.js` 必须先判 `code === 0` 是成功、再当失败处理，顺序反了会把 FAQ 命中弹成"请求失败" |
| **🔴 权限撤销后回放怎么处理** | **已修复（2026-10-15）**：FAQ 命中的 `sources` 是空的，回放脱敏曾因此绕过它。现在答案落库时带 `meta.faq_kb_id`（答案真正出自哪个库），`_touched_revoked_kb` 的判据并入它 —— 撤回授权后历史里的 FAQ 答案与引用答案同口径整条隐藏。⚠️ 判据刻意**不复用** `meta.searched_kb_ids`：那是"检索范围"而不是"答案触及的库"，拿它判会把在三个库里搜、只命中一个的答案误连坐 |

**FAQ 的答案不进向量库、不参与检索**（`test_faq_answer_is_not_vectorized` 钉着）。
它是"命中即返回"的快捷方式，与 RAG 是两条独立的路 —— 混进来会让"这个答案来自哪份文档"
说不清，而**可溯源正是这套系统最值钱的地方**。

---

## 已知限制与后续计划

| 项 | 现状 |
|---|---|
| 限流 | 已是**基于 Redis 的跨进程固定窗口**，`--workers N` 下配额也准（维度是登录用户）。降级方向是**放行**：Redis 不可用时不再计数，代价是那段时间额度失控 —— 所以 `/health` 会把 `redis` 单独报出来 |
| 会话记忆 | 两套并存。**会话内**：最近 5 轮进提示词（`CONVERSATION_MAX_HISTORY_TURNS`）。**跨会话长期记忆**已实现（`user_memories` 表 + `/api/memories`），但 **`USER_MEMORY_ENABLED` 默认关** —— 它等于给每次问答多塞一段上下文，得先有开/关两组数据才谈得上值不值。写入是**显式**的（用户主动"记住这件事"）；**没做**"每轮自动提炼"——那要多花一次模型调用，而且会把"刚才在聊什么"这类一次性内容也塞进长期记忆，越攒越脏 |
| 权限撤销与历史 | **三层都做了，判据只有一份**（`_touched_revoked_kb`）：① 回放**整条隐藏**（正文与引用一起换成提示语）；② 拼下一轮提示词时**整轮丢弃**（否则一句"把刚才那段再列一遍"就把原文顺着历史回了模型，2026-11-13）；③ **滚动摘要整段不拼**，且刷新时**不把被撤的旧摘要当合并原料**（`summary_kb_ids`，2026-11-13；存量行的处置 2026-11-14 修正为"一律不拼 + 重建"）。三条判据 = 引用列表 / 文档清单 `catalog_kb_ids` / FAQ `faq_kb_id`（后两条 2026-10-15 补齐），刻意**不看** `searched_kb_ids`。口径是**收回资料、不收回用户自己敲的字** —— 用户自己的提问与会话标题仍然保留，库里的正文也**只压制、不改写**。⚠️ 残留：未脱敏的消息仍会回显当时的 `searched_kb_ids`（只有库 id，不含内容）；摘要那层是**整段连坐**（判不出哪句话出自哪个库）；存量 `summary_kb_ids IS NULL` 的会话**一律不拼**（出处不可证明，理由见 §7），下次刷新时从筛过的轮次重建；⚠️ **摘要的可逆性分两层，别混为一谈**：**读侧压制是可逆的** —— 撤权时只决定"拼不拼"，**从不改写库里的 `conv.summary`**，所以临时收权再放权后，原摘要立刻恢复（回放与历史两层同样立刻恢复；`test_suppression_never_rewrites_the_stored_summary` 钉着这条线）。**只有写侧刷新那一层不可逆**：若撤权期间恰好又攒够轮次触发了摘要刷新，被撤轮次会从摘要输入里剔除、`summary_upto_id` 推进过它，那部分内容不再进入后续摘要，放权也回不来 —— 这是**刻意的安全设计**，否则每次刷新都会把被撤内容重新折进摘要、防线自己 decay（`test_summary_refresh_after_revocation_skips_the_withdrawn_turn` 钉这条）。简言之：**压制可逆、刷新剔除不可逆**，后者是拿不可逆换"被撤资料不会随刷新复活" |
| 数据保留 | 已有上限，三个独立的开关（0 = 不限）：会话数 `CONVERSATION_MAX_PER_USER`（超了**拒绝新建并提示**，不静默丢）、单会话消息数 `CONVERSATION_MAX_MESSAGES`（超了按**整轮**删最旧的）、`agent_logs` 保留 `AGENT_LOG_RETENTION_DAYS` 天。**没有调度器**，都在写入时机会式执行（审计清理按小时节流），每次真删都打 WARNING 带条数<br>⚠️ **`audit_logs` 永不清理，刻意不在上面三个开关里** —— 审计是"谁改了权限"的唯一凭据，它的价值随时间**增长**；`agent_logs` 是运行数据，可以过期。**别照它的样子给审计加 prune**，那是最不该有保留策略的一张表 |
| 追问指代 | **做过对照实验，结论是不做 query 改写**。用 8 篇同质文档（全都含"申请/审批/天"）测 14 组省略主语的追问：原话与人工补全的话各跑一次检索（`rerank=true`），**原话 top1 命中 13/14、改写 14/14 —— 只多 1 组，而有效样本（原话判错的组）只有 1/14，低于事前定下的门槛**，所以这个实验**不足以证明改写有价值**（这也是不做的主要理由，不是"改写没用"）。稳定成立的差别在**分数**：原话的 top1 相关分趋近 0（0.0074 ~ 0.24），改写后 0.66 ~ 0.99 —— "名次对了但依据几乎为零"，语料一变大就会失守。结论：当前规模下改写**不改变命中、只提高分数**，不值得为它多付一次模型调用与一次往返延迟；等语料变大、top1 真开始失准再回来做。**8 篇语料、14 组追问、两版完整结果与判定线见 `docs/benchmarks/query-rewrite.md`** |
| 历史压缩 | **已实现摘要压缩**（Phase 12）：滑出「最近 N 轮」窗口的旧轮次会被**增量**压成一段滚动摘要（`conversations.summary` + `summary_upto_id` + `summary_kb_ids`）并拼进系统提示词，所以长对话里更早聊过的内容不会凭空消失。**默认关**（`CONVERSATION_SUMMARY_ENABLED`）—— 它是一次"多调一次模型换上下文"的买卖，关掉时提示词与从前逐字一致。触发阈值 `CONVERSATION_SUMMARY_TRIGGER_TURNS`(10)、提示词预算 `CONVERSATION_SUMMARY_MAX_CHARS`(800)。⚠️ 它与消息上限有**交叉约束**：`CONVERSATION_MAX_MESSAGES` 必须 ≥ `(CONVERSATION_MAX_HISTORY_TURNS + TRIGGER_TURNS) × 2`，否则摘要永远攒不够输入（一次都不生成）而裁剪照常删 —— 所以启动时就会拒绝这种配置 |
| 相似度阈值 | 未启用 —— 样本不足时设高了会漏掉本该命中的资料（比噪声更糟），先在日志里累积「问题 → 命中分数」分布。⚠️ 注意：光累积**正样本**（库里有答案的问题）定不出这个阈值，需要的是"**明明库里没有**"时分数能到多高的上界 |
| 扫描件 PDF | 不支持（不做 OCR），无文本层时会明确报"可能是扫描件" |
| 流式输出 | **两条问答路都支持 SSE 流式**：纯 RAG 逐字吐（`POST /api/chat/stream`），Agent 吐**节点级进度**（`POST /api/agent/chat/stream`，Phase 14）—— 后者刻意不逐字输出答案，因为它的价值在"多步决策的进度"；真要逐字得给 `generate` 节点注入输出通道，留给后续 |
| 前端测试 | **两条互补的防线，都跟 vitest 无关**：① **纯逻辑**走 `node:test` 零依赖直跑（`npm test` —— 答案性质映射 / 导出 Markdown / 记忆开关 / 趋势图坐标四个模块），**不测组件渲染**；② 渲染与交互的边界靠一个 dev-only 的 SSE 故障模拟来补：`frontend/mock-sse.js`（vite `configureServer` 中间件），问答页顶部有一条虚线工具条（`import.meta.env.DEV` 门控，build 时整条不进产物），或直接开 `/?mock=<模式>`。八种模式：`normal` / `break`（吐 2 帧后断开）/ `http502`（502+HTML，验 transport 判据）/ `error`（流内 error）/ `hang`（首帧前挂 3s）/ `unsaved`（`done.saved=false`）/ `truncated`（`finish_reason='length'`）/ `withconv`（`done.conversation_id` 非 null）。**流式和非流式都走 mock** —— 否则降级重试会打到真后端、真花一次钱。⚠️ 它覆盖不到：真实反代的超时行为、浏览器端的渲染细节（逐字/节流/光标）、以及真 LLM 的 usage 是否回传 |
| 测试基建 | ✅ **已收敛**：所有"自己开 session"的路径（流式落库 / `done` 之后的收尾维护 / 后台文档解析）统一走 `app.db.session.new_session()` —— 测试只需 patch **这一处**。以前是**四处**各存一份工厂（`agent_service` / `rag_service` / `conversation_service` / `document_service`），靠 fixture 的 docstring 提醒"都要换"，而**漏 patch 的后果不是测试变红，而是静默写进真 MySQL**。⚠️ 今后新增"自己开 session"的路径请一律走它，别再引入第二个来源 |
| 登出语义 | 前端「退出」只清除本地 token；JWT 在服务端**不吊销**（后端无状态），仍然有效到过期。⚠️ 但**停用账号、改角色、改密码都能立刻生效** —— 分别靠实时查 `is_active`、实时读角色、以及 token 里的密码指纹（见第 5c 节） |
| 库级成员管理 | 后端支持库级 admin 管成员，但前端「成员」入口目前只给系统管理员（授权需要列全站用户，而 `/api/users` 限系统管理员） |
| Rerank | 已接入。`/chat` 默认开启，`/search` 默认关闭以便对比效果 |
