# 本机起服务：向量库栈（Milvus）与应用栈（api / web / mysql / redis）

Milvus 是**向量路与 Tier 1b 指标**的前置。第一节的命令是 2026-10-17 在一台
Windows 11 家庭版 + Docker Desktop 上**实际跑通**的；后面"应用栈"那一节是写好的配置，
**镜像没在这台机器上构建过**（原因和补齐的命令都写在那节末尾）。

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

端口：`19530`（gRPC，项目连这个）、`9091`（healthz/metrics）、`9000/9001`（MinIO 控制台）。
`.env` 里对应的就是 `MILVUS_HOST=127.0.0.1` / `MILVUS_PORT=19530`（默认值即如此）。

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
api 通过 `host.docker.internal` 打到宿主机暴露的 19530，不做跨 project 的网络耦合。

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

### 用 prod 环境跑之前必须做的一件事

compose 里 api 的 `APP_ENV=prod`。而 `APP_ENV=prod` 时应用**拒绝带着默认 JWT_SECRET 启动**
（`change-me` 是仓库里公开的字符串，带着它等于任何人都能自己签一个管理员 token）。
所以先换一个强值：

```bash
python -c "import secrets;print(secrets.token_urlsafe(48))"   # 贴进 .env 的 JWT_SECRET=
```

这不是给部署添堵：这条校验存在的意义就是"缺了它系统照常运行、而鉴权等于没有"。

### 库名与评测分开

compose 建的 `enterprise_kb` 是**应用**的库；评测走 `EVAL_MYSQL_DATABASE`
（默认 `enterprise_kb_eval`）。两个名字必须不同 —— 相同的话评测的"灌语料 + 删自己名下行"
会作用在业务 schema 上，所以 `evaluation/harness.py` 在连接**之前**就拒绝。

### 这份文件验证到了哪一步（说清楚，别假装跑过）

已验证（`tests/test_deploy_compose.py`，10 条 + 5 处变异验证）：

- **容器探活命令是真跑过的**：用一个假 `/api/health` 服务测过两种返回 ——
  全健康时退出 0，"HTTP 200 但 MySQL 挂着"时退出非 0。项目的健康接口**恒返回 200**，
  差别只在 body 的 `code`，所以任何 `curl -f` 式的探活都会永远绿。
- `.dockerignore` 挡住了 `.env`，且两个 Dockerfile 都没有 `COPY . .`（两道墙互为备份）。
- 入口脚本先 `alembic upgrade head` 再 `exec uvicorn`：否则 `main.py` 一被 import 就
  `init_db()`，表不全时抛的 RuntimeError 在容器日志里长得像"应用崩了"。
- api 的 `MYSQL_HOST/REDIS_HOST` 盖掉了 .env 里的 127.0.0.1（容器里那指容器自己）。

**未验证：镜像没构建过。** 这台机器 Docker Hub 直连不通，需要下面那套镜像站 retag，
而拉基础镜像是他的动作。要构建的基础镜像一共 5 个：

```bash
# python:3.12-slim  node:20-alpine  nginx:1.27-alpine  mysql:8.0.36  redis:7-alpine
for i in library/python:3.12-slim library/node:20-alpine library/nginx:1.27-alpine \
         library/mysql:8.0.36 library/redis:7-alpine; do
  docker pull docker.m.daocloud.io/$i && docker tag docker.m.daocloud.io/$i ${i#library/}
done
```

（`quay.io` 直连可用，etcd 那个不用绕。命令与本文件上面 Milvus 那节同源。）

## 剩下的缺口

1. **`docker compose up` 之后没做过端到端验收**：上传文档 → 向量化 → 问答 → 看引用。
   上面那些是配置层的正确性，不等于功能跑通。
2. **前端的生产构建只在 vite 层面成立**：`npm run build` 是否在 CI/容器里跑得动没验过
   （`npm ci` 需要 npm registry 可达）。
3. **多副本会并发跑迁移**：入口脚本按"启动即升级"写，单机部署没问题；
   要上多副本得把它改成一次性 job，而不是加个 sleep 假装解决了。
