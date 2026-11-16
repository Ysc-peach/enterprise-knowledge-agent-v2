# 本机起服务：向量库栈（Milvus）与应用栈（api / web / mysql / redis）

Milvus 是**向量路与 Tier 1b 指标**的前置。第一节的命令是 2026-10-17 在一台
Windows 11 家庭版 + Docker Desktop 上**实际跑通**的；"应用栈"那一节也在
2026-10-19 晚**真构建、真跑过一遍端到端**（走 nginx 的 8080），
那节里列了当场炸出来的四个缺陷和各自的守卫。

## 一次性：起 Milvus standalone

```bash
cd deploy
docker compose up -d
docker compose ps          # 等 milvus-standalone 显示 (healthy)，冷启动约 10~60 秒
```

内容是官方发布资产 `milvus-standalone-docker-compose.yml` @ **v2.6.25**
（etcd v3.5.25 + minio + milvus，自带 healthcheck），逐字未改，只删了开头那行
Compose v5 已忽略、每次运行都会刷警告的 `version: '3.5'`。要升级就重新下载覆盖：

```bash
curl -sSL -o docker-compose.yml \
  "https://github.com/milvus-io/milvus/releases/download/v2.6.25/milvus-standalone-docker-compose.yml"
# 然后把开头 `version: '3.5'` 那行删掉
```

端口：`19531`（gRPC，项目连这个）、`9091`（healthz/metrics）、`9000/9001`（MinIO）。
**容器内的端口一个没动**（上游那几个号还照着用），挪的只是**宿主侧发布端口**：
Milvus 从 19530 让到 19531，MinIO 保持 9000/9001 但改绑 `127.0.0.1` 且可覆盖。
`.env` 里对应的是 `MILVUS_HOST=127.0.0.1` / `MILVUS_PORT=19531` / `MILVUS_HOST_PORT=19531`。
为什么不再是 19530、为什么要绑 loopback：见下一小节。

### 端口 19531：本机把 19530 让给了另一个项目

这台机器上另有 `hospital-demo-ai` 那一栈在听 `19530`。两个栈抢同一个宿主端口时，后起来的
那个只会绑定失败，而端口写死时唯一的修法是去关别人的进程 —— 所以本项目让到 **19531**，
并做成可覆盖的（`deploy/docker-compose.yml` 里那条是
`"127.0.0.1:${MILVUS_HOST_PORT:-19531}:19530"`）。**compose 那一侧**避让时只改这一个变量，
两个 compose 文件都读它：

```bash
MILVUS_HOST_PORT=19532 docker compose -f deploy/docker-compose.yml up -d
MILVUS_HOST_PORT=19532 docker compose --env-file .env -f deploy/docker-compose.app.yml up -d --build
```

⚠️ **宿主直跑那条路径要另外跟上**：上面两条命令里的 shell 变量只影响 compose 插值，
不会改 `.env` 文件，而 `.env: MILVUS_PORT` 管的正是"在宿主机上起应用 / 跑
`evaluation.report --mysql`"。只改 `MILVUS_HOST_PORT` 的话，那条路径仍连 19531 ——
避让之后那个端口上可能已经没有本项目的库，或者躺着别人的。所以完整的避让是**两行同值**：
把 `.env` 的 `MILVUS_HOST_PORT` 与 `MILVUS_PORT` 一起改成新端口（compose 与宿主直跑就都跟着走），
或者临时用上面的命令覆盖 compose 那一侧、同时手工把 `.env: MILVUS_PORT` 改成同一个值。
模板里这三处一致由 `test_env_template_agrees_with_compose_on_both_milvus_ports` 守着。

**绑 127.0.0.1 不是风格问题**：上游那份写的是裸 `"19530:19530"`，Docker 把它绑到 `0.0.0.0`，
而 standalone 默认不开鉴权 —— 内网里任何一台机器都能直连它读走全部向量。贵的那笔是这条路径
**绕过应用层的全部权限过滤**：`knowledge_base_id` 过滤和角色可见性都是
`app/rag/vector_store.py` 拼查询时用代码加的，不经过那条路径的人不受它约束。
（`9091` 那条 healthz/metrics 仍按上游原样发布，本次没动。）

**为什么两处端口必须一起改**：api 容器的 `MILVUS_HOST` 是 `host.docker.internal`
（宿主机网关），所以它连的是**宿主发布端口**，值来自应用栈里
`MILVUS_PORT: ${MILVUS_HOST_PORT:-19531}` —— 那是 **compose 插值**（`docker compose` CLI 渲染
时从 shell 环境 / `--env-file` 指的 .env 里取），**不是**容器里现读的一个变量。
另一头的 `.env: MILVUS_PORT` 管的是"在宿主机直接跑应用 / 跑 `evaluation.report --mysql`"那种
情形。任一处漂了，最坏的表征**不是连不上，而是连上了一个健康的 Milvus**：
对面真的是 Milvus、`/api/health` 全绿、评测照跑，而那个库属于另一个项目。
所以这三条守卫在 `tests/test_deploy_compose.py`：

- `test_app_stack_states_the_milvus_port_it_connects_to` —— 应用栈必须显式写那一行
  （BASE 上缺它，这条就是本次的 RED）；
- `test_milvus_stack_publishes_loopback_with_overridable_host_ports` —— 绑 loopback + 可覆盖；
- `test_app_and_milvus_stack_agree_on_the_default_milvus_port` —— 两个文件解析出的默认值相等。

改完不启动任何容器就能自检（`config` 只渲染）：

```bash
docker compose -f deploy/docker-compose.yml config | grep -A1 "target: 19530"   # 期望 published: "19531"
```

## Docker Hub 直连不通时（本机实测）

`docker compose up -d` 第一次**失败**，报的是：

```
failed to resolve reference "docker.io/milvusdb/milvus:v2.6.25":
Head "https://registry-1.docker.io/v2/milvusdb/milvus/manifests/v2.6.25": EOF
```

探测结论：`registry-1.docker.io` 不可达，`quay.io` 与 `docker.m.daocloud.io` 可达。
所以 Hub 上的两个镜像走镜像站拉、再 retag 成 compose 里的名字，etcd 直接走 quay.io：

```bash
for i in "milvusdb/milvus:v2.6.25" "milvusdb/minio:RELEASE.2024-12-18T13-15-44Z"; do
  docker pull "docker.m.daocloud.io/$i" && docker tag "docker.m.daocloud.io/$i" "$i"
done
docker pull quay.io/coreos/etcd:v3.5.25
docker compose up -d
```

**为什么 retag 而不是把镜像地址直接写进 compose**：compose 文件保持与上游逐字一致，
升级时重新下载覆盖就行；换镜像站是**这台机器的网络问题**，不该固化进仓库配置。

## 验证它真的能用（别看容器状态就下结论）

容器 `healthy` 只说明进程活着。真正的判据是项目自己的代码能连上并跑通读写：

```bash
RUN_MILVUS_INTEGRATION=1 pytest tests/test_vectors_integration.py -v
```

5 条用例，用**哑元向量**（不需要 embedding key、不花钱）、9 亿号段的 kb_id（不撞真实数据）、
跑完自删。它们盯的是单元测试测不到的东西：pymilvus 3.x 的主键结构、`page_number=None`
能否原样读回、服务端 `knowledge_base_id` 过滤是否真生效、Strong 一致性下删除后条数是否真降。

2026-10-17 实测：5 passed；`vector_store.health()` 返回 `server_version=2.6.25`、
集合 `document_chunks` 存在；跑完 `count()=0`、`list_kb_ids()=[]`（没留残留数据）。

顺手检查残留（集成测试自删，但值得有一条能查的）：

```bash
python -c "from app.rag import vector_store as vs; print(vs.health(), vs.count(), vs.list_kb_ids())"
```

## 数据在哪、怎么清

`deploy/volumes/{etcd,minio,milvus}` —— 已 gitignore（几十 GB 且是机器私有状态）。

```bash
docker compose down          # 停，保留数据
docker compose down -v && rm -rf volumes   # 连数据一起清（确认里面没有真东西再敲）
```

## 本机 Redis（给原生跑 uvicorn 用）

限流是 Redis 固定窗口，`/health` 会把 redis 单独报出来，所以本机开发也想让它绿。
**用 Docker 跑一份 redis:7，而不是解压本机那个 2016 年的 Windows 版**：

`D:\Redis\Redis-x64-3.2.100.zip` 解压出来的 3.2.100 能用 `protocol=2` 连上，
但 redis-py 8 默认发 **RESP3 握手（`HELLO`）**，Redis 6 以下没有这个命令，
直接 `ResponseError: unknown command 'HELLO'`。要么把客户端钉回 RESP2（改产品代码去迁就
一个九年前的二进制，不值），要么换服务端 —— 换服务端还顺带和生产对齐了。

```bash
# 一次性：拉镜像（Docker Hub 直连不通，走镜像站再 retag，同 Milvus 那节的做法）
docker pull docker.m.daocloud.io/library/redis:7-alpine
docker tag docker.m.daocloud.io/library/redis:7-alpine redis:7-alpine

# 起服务。密码从 .env 读，不写进命令行历史；只绑 127.0.0.1，不暴露到内网
PW=$(.venv/Scripts/python -c "from app.config import settings;print(settings.REDIS_PASSWORD)")
docker run -d --name enterprise-kb-redis --restart unless-stopped \
  -p 127.0.0.1:6379:6379 redis:7-alpine \
  redis-server --requirepass "$PW" --maxmemory-policy allkeys-lru

docker ps --filter name=enterprise-kb-redis --format "{{.Names}} {{.Status}} {{.Ports}}"
```

`.env` 里对应的是 `REDIS_HOST=127.0.0.1` / `REDIS_PORT=6379` / `REDIS_PASSWORD=<同一个值>`。
⚠️ 这两项曾经是占位符 `your_redis_host` / `your_redis_password` —— 那种状态下
`/health` 永远红，而且报的是"连不上"，不会提示你配置没填。

验证（不启动应用也能查）：

```bash
RUN_REDIS_INTEGRATION=1 .venv/Scripts/python -m pytest tests/test_limiter_integration.py -v
.venv/Scripts/python -c "from app.api import health; print(health._probe_all())"
```

**和 `docker-compose.app.yml` 的关系**：那份 compose 里也有一个 redis，但它**不映射端口**
（只服务容器内的 api）。所以本机"应用跑在宿主机 + Redis 跑在独立容器"这个组合不冲突；
真要全容器化，就把这个独立容器停掉：`docker stop enterprise-kb-redis`。

## 应用栈：api + web + mysql + redis

`docker-compose.app.yml` 是**应用**的那一份，和上面 Milvus 那份是两个独立 project。
刻意不合并：Milvus 那份是官方发布资产（etcd/minio 的版本、健康检查、内部网络都跟着上游走），
把它和我们的服务写进一个文件，以后每次升 Milvus 都要重新对一遍 diff。
api 通过 `host.docker.internal` 打到宿主机**发布出来的** Milvus 端口（默认 19531，
可覆盖 —— 见上面"端口 19531"那一节），不做跨 project 的网络耦合。

```bash
# 1) 先起向量库
docker compose up -d && docker compose ps        # 等 healthy

# 2) 再起应用栈。--env-file 是必需的：compose 只做它自己目录旁 .env 的插值，
#    而我们的 .env 在仓库根（MYSQL_PASSWORD 要同时喂给 mysql 服务和 api 容器）
docker compose --env-file .env -f deploy/docker-compose.app.yml up -d --build

# 3) 看探活
docker compose -f deploy/docker-compose.app.yml ps
curl http://127.0.0.1:8000/api/health            # 前端：http://127.0.0.1:8080
```

访问入口只有两个：`8080`（web，nginx 静态 + `/api` 反代）与 `8000`（api）。
**MySQL / Redis 不映射端口** —— 这台机器上本来就有一个原生 `MySQL80` 服务占着 3306，
再映射一次只是多一个"两个 3306 谁是谁"的坑，而在公司电脑上把数据库端口暴露到内网
是一条真实的攻击面。

端口被本机其它开发服务占用时可以挪开，默认值不变：

```bash
WEB_PORT=18080 API_PORT=18000 docker compose --env-file .env -f deploy/docker-compose.app.yml up -d
```

这条不是假想的坑（2026-10-29 实测）：本机另有 node 与 python 服务占了 8080 / 8000，
而 Windows 上更精确的监听（`127.0.0.1:8000`）会抢走同端口 `0.0.0.0:8000` 的连接。
最阴的地方在于**所有健康信号都是绿的**：`docker port` 显示绑定成功、四个容器全
healthy、compose 退出码 0，只有 `curl` 拿回来的 404 里露出 `X-Powered-By: Express`
和 `Server: WSGIServer` —— 那一眼就不是 FastAPI。看到这种响应先怀疑端口，不要怀疑应用。

顺带一条量具上的坑：这台机器有系统 HTTP 代理，`httpx` 会读 `HTTP_PROXY` 把
`127.0.0.1` 的请求也送进代理（于是自检验证脚本拿到空响应，而 `curl` 是好的）。
验证本机服务时要用 `httpx.Client(trust_env=False)`，或者直接用 curl。
上游那几次 embedding / 重排的读超时走的也是这层代理。

### 用 prod 环境跑之前必须做的一件事

compose 里 api 的 `APP_ENV=prod`。而 prod 时应用**拒绝带着公开的 JWT_SECRET 启动**。
"公开"的判定有两个来源，缺一不可：

1. 代码里的默认值 `change-me`；
2. **`.env.example` 里那一句**（`app/config.py` 启动时现读模板来比对）。

第 2 条是 2026-10-19 第一次真跑应用栈补上的：模板那句占位符**长度够 37 字符**，
只比"等于默认值"和"够不够 32 位"这两条一起放行 —— 而 `cp .env.example .env` 正是
别人 clone 下来做的第一件事，于是 prod 带着一个仓库里公开的密钥起来了，接口照常、
日志照常。按前缀猜也不行（模板写的是 `change_this_…`，不是 `change-me…`），
所以改成**以模板本身为数据源**：模板改了占位符，校验自动跟上。

```bash
python -c "import secrets;print(secrets.token_urlsafe(48))"   # 贴进 .env 的 JWT_SECRET=
```

不换的实际表现不是"有安全风险"这种抽象说法：**`import app.config` 就抛**，
容器连 `alembic upgrade head` 都跑不到。而校验看不见自己的数据源时（镜像里没有模板）
同样拒绝启动，不放行。

这不是给部署添堵：这条校验存在的意义就是"缺了它系统照常运行、而鉴权等于没有"。

### 库名与评测分开

compose 建的 `enterprise_kb` 是**应用**的库；评测走 `EVAL_MYSQL_DATABASE`
（默认 `enterprise_kb_eval`）。两个名字必须不同 —— 相同的话评测的"灌语料 + 删自己名下行"
会作用在业务 schema 上，所以 `evaluation/harness.py` 在连接**之前**就拒绝。

### 这份文件验证到了哪一步

**跑过了**（2026-10-19 晚；5 个基础镜像经镜像站 retag 后构建，命令见下一小节）：

- `enterprise-kb-api:dev` 与 `enterprise-kb-web:dev` 都**真构建成功**。容器里 9 条迁移跑通、
  `APP_ENV=prod` 下调试台没挂载、经 `host.docker.internal` 连上宿主 Milvus 2.6.25、Redis 认证通过。
- 端到端**走 8080 经 nginx**（不是直连 api）17 项全绿：健康四项、SPA 未知路由回落 index.html、
  **并发**上传 2 份都走到 completed、向量化 `flushed=true`、混合检索 `retrieval_path=both`、
  答案含正确数字且**引用正文里真有那个数字**、SSE 经 nginx 确实增量到达
  （首块 1.55s → 末块 3.03s、18 个不同时刻，不是攒到最后一次性冲出来）、
  1.5MB 上传没被 413 拦、删干净后 `orphan_vector_count=0`。
- 配置层守卫 `tests/test_deploy_compose.py` **14 条**；其中 api 探活那条是把 compose 里的
  命令**原样执行**、对着假 `/api/health` 跑的（全健康退 0，"HTTP 200 但组件挂着"退非 0）。

第一次跑起来炸出四个真缺陷，都已修 + 各配一条守卫：

| 症状 | 根因 | 修法 |
|---|---|---|
| `npm ci` 跑两分半后 ECONNRESET | 依赖层没 COPY `frontend/.npmrc`，容器里退回官方 registry；而那份 .npmrc 是**仓库既有约定** | `.npmrc` 并进依赖层 |
| api 连不上库 `Access denied for 'root'` | `${MYSQL_PASSWORD:?}` 后面跟的那句中文被 YAML 当成值拼了上去 → root 密码实测 38 字符 | 报错文案写进花括号**里面** |
| mysql 报 healthy，可密码根本不对 | **`mysqladmin ping` 认证失败也返回 0**（同一条命令实测 wrongpass：ping 退 0、status 退 1） | 探活改用 `status` |
| prod 带着公开密钥起来了 | 占位符长度够、又不等于代码默认值，两条旧规则一起放行 | 以 `.env.example` 为数据源；查不到模板时拒绝启动 |

第三行和本文件上面反复强调的是同一种病：**看不见问题的检查比没有检查更坏** ——
`api` 的 `depends_on: service_healthy` 拿到的是绿色放行，"库密码不对"这种整体起不来的
故障会被编排系统当成"依赖已就绪"。

`.dockerignore` 里还藏着一个连环坑：`.env.*` 把 `.env.example` 也排除了，所以只加
`COPY .env.example ./` 会直接构建失败（`"/.env.example": not found`），必须再补一条
`!.env.example`，而且顺序要在排除项**之后**。

### 2026-10-27 复跑：又炸出一条更难看见的

宿主机 MySQL 服务停启之后，`document_chunks` 的 **FULLTEXT 辅助索引与基表失配** ——
`MATCH ... AGAINST` 对**任何**中文词都返回 0 行（natural / boolean 两种模式都是，
连只命中一行的词也是），而 `SELECT 1` 通、向量路照常出结果、接口照常 200。
也就是说「混合检索」静默退化成「向量单路」，`/health` 与评测都不会报。

- **判据**：同一个探针词在两条召回路上各跑一次，**字面路有行而 FULLTEXT 路空** 才叫故障
  （不看 MATCH 的绝对条数 —— 0 行也可能只是这个词库里真没有）。
- **处置**：`OPTIMIZE TABLE document_chunks`（InnoDB 走 recreate+analyze），
  **与重新向量化无关**，这条写进自检结论里就是为了拦住点错按钮的人。
- **落成了自检项** `keyword_path ∈ {ok, not_usable, empty, unknown, probe_failed}`，
  「系统状态」与「知识库」两张卡都显示。顺手证伪了一个假设：InnoDB 自然语言模式那句
  「词频 >50% 当停用词」对 ngram 的 2-gram **不生效**（实测 60% 频次的词照常召回）。
- 在演示栈上**真删了一次索引**去验这条自检：MySQL 报的是 1191 而不是返回空，
  所以「探测失败」必须和「本方言没有第二条召回路」分成两个值 —— 混成一个时界面写的是
  「本环境没有第二条召回路」，听起来像开发环境的正常限制，而事实是线上关键词路挂了。
  验完按迁移原样 DDL 装回（`CREATE FULLTEXT INDEX ... WITH PARSER ngram`），复测 `ok`。
- **几个小时后复发了一次，这次是自检先叫的**：门控用例直接给出
  `not_usable —— 3 个探针词召回 2 行，FULLTEXT 路一条都不回 … OPTIMIZE TABLE document_chunks`，
  照这句做完 42 条门控全绿。触发顺序还没锁定（第一个嫌疑是 alembic 往返，
  已用实验排除：单独跑完 `test_migrations` 的 downgrade/upgrade，索引照样召回）。
  "会复发"和"复发时被守卫发现、且它给的处置是对的"这两件事同时成立，
  比一条从没用上的检查值钱。
- 测量口径也错过一次：用 `iter_bytes(65536)` 量 SSE，8.4KB 的流被攒成 1 个块，
  看起来像 nginx 在缓冲；换成网络层分块后是 128 块跨 1.94s 到达。**先怀疑量具再怀疑被测物。**

今日门控与端到端：MySQL 组 36+5、Redis 组 2、Milvus 组 6 全绿；重建两个镜像后经 nginx 的
e2e 15 项通过（含 `retrieval_path=both`、引用带 `transcribed` 且同文档不同块分别真假）。

拉基础镜像的命令（这台机器 Docker Hub 直连不通；`quay.io` 可用，etcd 那个不用绕）：

```bash
# python:3.12-slim  node:20-alpine  nginx:1.27-alpine  mysql:8.0.36  redis:7-alpine
for i in library/python:3.12-slim library/node:20-alpine library/nginx:1.27-alpine \
         library/mysql:8.0.36 library/redis:7-alpine; do
  docker pull docker.m.daocloud.io/$i && docker tag docker.m.daocloud.io/$i ${i#library/}
done
```

镜像站只是这台机器的网络问题，**不该固化进 compose/Dockerfile**（所以是 pull 完 retag
回原名，而不是把 compose 里的 image 改成镜像站地址）。

## 剩下的缺口

1. **多副本会并发跑迁移**：入口脚本按"启动即升级"写，单机部署没问题；
   要上多副本得把它改成一次性 job，而不是加个 sleep 假装解决了。
2. **CI 没跑过**：14 条 deploy 守卫只在这台机器上成立，没有任何工作流在干净环境里复验过。
3. **前端生产构建只成功过一次**：`npm run build` 在这次容器构建里通了，不等于可重复
   （依赖 npmmirror 的可用性）。
