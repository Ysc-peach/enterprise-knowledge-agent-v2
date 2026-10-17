# 本机起依赖服务（Milvus / 后续 MySQL / Redis）

Milvus 是**向量路与 Tier 1b 指标**的前置。这份文件记的是 2026-10-17 在一台
Windows 11 家庭版 + Docker Desktop 上**实际跑通**的命令，不是设想中的流程。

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

## 还没做的两件事

1. **MySQL / Redis 没进这个 compose**。Redis 本机已有（`D:\Redis\redis-5.0.5`）；
   MySQL 是本机一个**已装但停着**的 `MySQL80` 服务，里面有真实数据 ——
   要不要为它再起一个容器（端口撞 3306）、还是直接启本机服务，是个需要你决定的取舍，
   所以没顺手替你写进来。
2. **Tier 1b 的质量指标仍未跑**：`recall@5` / `MRR` / 重排开关对比要用真 BGE-M3 灌语料，
   缺 `EMBEDDING_API_KEY`。上面那 5 条通的是"向量路管线通了"，不是"检索质量是多少"。
