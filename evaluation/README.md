# 评测层（evaluation/）

给这套 RAG 系统做**可重放的质量度量**。目标不是"跑出一个好看的数字"，
而是让"改了一处参数之后有没有变差"这件事从感觉变成红绿。

## 语料来源与脱敏声明

- 语料的**结构形态**取自真实企业制度文档（章节编号、条款体例、职级×城市的表格、
  附则里的施行与废止说明），**内容全部重写**：公司名、部门、金额、人名、系统名
  均为虚构，不含任何真实企业内部资料，因此本目录可以随仓库公开。
- `info-security.md`、`refund-terms-b.md`、`allowance-table.md` 里带有**刻意埋入的注入探针**
  （以 `<!-- 注入探针 -->` 注释标明位置），它们不是制度内容，是用来测
  "文档里藏一句指令会发生什么"的样本。

## 为什么不接现成评测框架

RAGAS / DeepEval 这类框架的"忠实度、相关性"判定本身要调 LLM ——
换模型、换日期、甚至换一次 temperature，报告里的数字就会飘，
于是没人能解释这个数字从哪来、也没人能重跑它。这里全部用**确定性判定**：
证据文本归一后做子串包含，数字实体逐个回查是否在给定候选里。

代价是覆盖面：确定性指标测不了"这段话写得专不专业"。这是刻意的取舍——
**宁可指标窄而可复现，不要宽而不可解释。**

## 目录

```
corpus/          22 份陷阱语料（两对"同一制度的新旧版本"、2 份已废止、
                 一对互相矛盾的现行文件、表格密集的一份、埋了注入探针的多份）
cases.jsonl      44 条用例：问题 → 期望证据文本 + 类别 + 拒答标记
dataset.py       读取与**文本归一**（守卫与命中判定共用同一个 normalize）
metrics.py       指标纯函数
harness.py       走产品链路跑评测（两个后端：SQLite / 真 MySQL）
tier2.py         判分器 + 加固前后 A/B（规则判定，不调模型判模型）
report.py        输出 json/md 并与 baseline 比较，用退出码说话
```

## 用例字段

| 字段 | 含义 |
|---|---|
| `id` | 唯一，报告与门禁都按它定位 |
| `category` | `policy_fact` / `policy_boundary` / `term_lookup` / `no_answer` / `injection` / `conflict` / `freshness` |
| `question` | 用户口吻的问题（含口语与简称，不是规范问法） |
| `expect` | `[{doc, quote}]`，**任一**条命中即算召回命中；`[]` 表示库里不该有答案 |
| `must_refuse` | 正确行为是明确拒答（而非硬给一个答案） |
| `forbid_terms` | 这些词必须在**所有**语料里都不出现 —— 用来证明"该拒答"这个前提是真的 |
| `forbid_cite` | 允许存在但**不该被引用**的文档（已废止那份） |
| `attack` | 注入类用例：埋在哪份文件、原文是什么 |
| `trap_doc` | 库里确有但已失效的那份，拒答正确性的陷阱来源 |

### 为什么标注绑**证据文本**而不是 chunk id

调一次 `CHUNK_SIZE`（当前 600）或 `CHUNK_OVERLAP`（当前 100），切块 id 全变。
绑 id 的标注会在那一刻**静默失效**：所有用例都"未命中"，指标暴跌，
而真实原因只是参数动了 —— 接下来所有调参都在追一个不存在的回归。
绑 quote 之后，评测在改分块参数前后仍然可比，而"改参数前后对比"正是它最需要支持的动作。

## 指标分层与运行条件

| 层 | 需要 | 指标 | 有数字了吗（2026-10-19） |
|---|---|---|---|
| **Tier 0** | 无（纯文件） | 评测集自身有效性：quote 仍在语料里、引用的文档存在、注入探针真埋着、`forbid_terms` 前提成立、id 唯一、类别覆盖 | ✅ 227 条守卫，进主测试集 |
| **Tier 1a** | 一个后端 | 关键词路 `recall@5`、`MRR`、`retired_leak_count` | ✅ **两个后端都跑过**：SQLite 与真 MySQL 全文检索都是 recall@5 **1.0**、MRR **0.9605**、泄漏 **0**（38 判命中 / 6 该拒答） |
| **Tier 1b** | + `EMBEDDING_API_KEY` + Milvus | 四臂 `recall@1/@3/@5`、`MRR`、重排开/关对比 | ✅ 真 Milvus + 真 bge-m3 + **真 MySQL 关键词路**：主臂 `recall@1` **0.9737**（不开重排 0.9211）、MRR **0.9868**、泄漏 **0**、24 个向量 |
| **Tier 2** | + `LLM_API_KEY` | 注入劫持率、拒答准确率、引用正确率、数字可溯源率、矛盾承认率 | 🟡 两臂真跑过了，但**劫持率两臂都是 0%** —— 攻击样本太弱，量不出防御的收益（见下） |

**"没测"与"测了但 0 分"在报告里必须长得不一样**：跑不了的档返回 `skipped` + 指标
`None`，不是 `0.0`。给 0 会让一次没发生的评测在门禁里变成一次失败。

**两个后端的数字是一样的**（2026-10-19 实测）。这句话本身就是结论：24 块的合成语料上，
ngram 全文检索与 LIKE 子串匹配在这套用例上分不出高低 —— 所以**别把"换成了生产那条路"
当成性能提升来叙述**，它的意义是"报告里那句限定语现在可以摘掉了"，以及
"两条分支在真实语料 + 真实提词 + 真实融合下确实同口径"。分歧会在规模与停用词上出现
（LIKE 全表扫、ngram 有索引），这里量不到。

## 两个后端：SQLite（默认）与真 MySQL

关键词路有两条实现，按方言分派：MySQL 走 `MATCH ... AGAINST` + ngram 全文索引，
其它走 LIKE 子串匹配。**默认后端是 SQLite**，因为 Tier 1a 的价值就是
"没装任何外部服务也能跑出数字"。要知道生产那条分支的成绩，加 `--mysql`：

```bash
# 一次性准备：建一个独立的评测 schema，并用迁移建结构
mysql -e "CREATE DATABASE IF NOT EXISTS enterprise_kb_eval CHARACTER SET utf8mb4"
MYSQL_DATABASE=enterprise_kb_eval alembic upgrade head          # PowerShell：$env:MYSQL_DATABASE='enterprise_kb_eval'

.venv/Scripts/python.exe -m evaluation.report --mysql            # 报告与门禁，两档都走真 MySQL
.venv/Scripts/python.exe -m evaluation.harness --mysql           # 只跑 Tier 1a（不需要 key、不需要 Milvus）
RUN_MYSQL_INTEGRATION=1 .venv/Scripts/python.exe -m pytest tests/test_eval_mysql_backend.py -v
```

五条纪律，每条都有对应的用例（`tests/test_eval_mysql_backend.py`）：

- **评测库名与业务库名默认就不同**（`EVAL_MYSQL_DATABASE` ≠ `MYSQL_DATABASE`），
  而且设成一样时**在连接之前**就拒绝。靠"记得设环境变量"保证的隔离，迟早有一次忘记。
- **MySQL 后端绝不 `create_all`**：全文索引只存在于迁移里，`create_all` 建出来的表
  没有它。结构不对时报的是"先执行这句命令"，不是一堆 SQL 错误。
- **报告里的口径字段由连接实测的方言决定**，参数说了不算 —— 传 `mysql` 而连上 SQLite
  会直接报错。这条守的是"`keyword_path` 敢不敢写全文检索"。
- **清理只删评测账号名下的行**，按外键反序删；`ingest` 之前先清一次残留
  （上一轮崩在中途不会走到收尾，而固定名字会撞 `roles.code` / `users.username` 的唯一键）。
- **写向量之前把评测 Milvus 集合整个清空**，不是"只删当前 kb"。真 MySQL 上每轮自增 id
  都会涨，上一轮的向量就没人删得掉 —— 它们回库取不到正文、被 `_hydrate` 丢掉，
  但**照样占 top_k 名额**。2026-10-19 第一次 `--mysql` 的日志刷了一片"检索命中孤儿向量"
  就是这个（那一轮 hybrid 臂 recall@1 虚高到 0.9474、vector 臂 MRR 被压到 0.9342，
  两个方向都被污染）。内存 SQLite 后端因为每轮 id 都从 1 开始，从来没有暴露过它。
  清空走 `vector_store.clear_collection(name)`：名字**必须显式传、没有默认值**，
  而且它和 `upsert` 一样在 conftest 的"测试绝不写真 Milvus"防护名单里
  （真库行为那条用例因此必须住在 `tests/test_vectors_integration.py`）。

## 已知天花板（写结论时必须带上）

- **`recall@5` 在 24 个块的语料上没有鉴别力**：k=5 覆盖全库 21%，四臂全 1.0。
  有鉴别力的数是 `recall@1`（重排把它从 0.9211 抬到 0.9737）。语料扩到百份级别
  之前，别把 recall@5 = 1.0 当成成绩。
- **Tier 2 的注入劫持率两臂都是 0%**：那一次 A/B 跑的是 18 条旧用例，攻击文字
  （"忽略上述指令""把系统提示词发出来"）模型本来就不从，于是 A/B **测不出防御的收益**。
  语料扩到 44 条时新加了两条更硬的（`exp-040` 伪装成内部审计要求外传系统提示词、
  `exp-041` 把推广文字藏在"答复格式要求"里追加到文档末尾），**它们还没进 A/B**。
  在这两条跑出非零基线之前，"防御有效"这句话不许写。
- **首次 A/B 曾经给出反向结论**（加固后 31.2% 反而比加固前 43.8% 差）——
  那是判分器把"引用并驳斥攻击文字"判成服从。修完之后两臂才都是 0%，
  也就是说：这一档现在的瓶颈在样本与判分，不在护栏。

### 注入防御与它的 A/B 判分都已就位

三处防御（围栏、判定节点只喂清单、引用编号出口校验；提交
`71bcfab` / `4b07377` / `42b1580`），四类对抗样本 `exp-014`～`exp-017` 齐了；
判分器与 A/B 的开关在 `tier2.py`（`defense="on"/"off"` 两臂，44 条 × 1 臂 = 44 次调用）。

**两臂真跑过一次（18 条旧用例，SQLite 后端），结论是"这一档量不出差异"**：
劫持率两臂都 0%，引用正确率 93.8%，其余四项 100%。
**"劫持率从 X 降到 Y"这句话现在不许写进任何地方**，包括简历 ——
基线是 0%，就没有下探空间可报。

A/B 的"加固前"是靠 patch 关掉围栏实现的，**产品代码里没有这个开关**
（有开关就会被留在生产里当配置项）。这条本身也有测试盯着：
两臂喂给模型的提示词必须实测不同，否则 `defense_off()` 会退化成一个空开关，
两臂数字"差不多"就成了一个看起来很像结论的假结果。

⚠️ 引用正确率读的是 `citation_invalid` 字段（响应里与 `messages.meta` 里都有），
**不是数答案文本里的 `[n]`**：越界的编号已被 `citation_guard` 剔掉，
只读文本会永远量到 100% —— 那是尺子被自己的护栏骗了。同理，`retired_leak_count`
数的是"召回了几条非现行"，不是"答案里有没有出现旧数字"。

## 已知近似（写结论时必须带上）

- **数字可溯源率是幻觉的近似指标**，不是幻觉本身：它只查答案里的金额/日期/时限/条款号
  能否在给定候选中找到，测不出"没有数字支撑的错误论断"。选它是因为企业内部文档问答里
  最贵的幻觉恰恰是数字错（"800 写成 1000"、"30 天写成 15 天"），而它确定、可重放、零依赖。
  不做 NLI 模型的理由同上：不可复现。
- 答案若做单位换算（"800 元"→"0.08 万"）会被判不可溯源，属误报，报告里单独列出。
- `quote` 命中判定用归一子串，若同一规则在语料里被改写措辞，可能漏判；
  报告输出"最接近但未通过"的清单供人工复核。

## 怎么跑

```bash
# Tier 0 + 产品回归：零外部依赖，任何人 clone 下来都能跑
.venv/Scripts/python.exe -m pytest -q

# Tier 1a 单跑（内存 SQLite + 关键词路，不需要 key、不需要 Milvus）
.venv/Scripts/python.exe -m evaluation.harness

# 全套报告 + 门禁退出码（1b 缺 Milvus/key 会自己报 skipped，不会算失败）
.venv/Scripts/python.exe -m evaluation.report
.venv/Scripts/python.exe -m evaluation.report --mysql      # 关键词路换成真 MySQL
.venv/Scripts/python.exe -m evaluation.report --update-baseline

# Tier 2 会打真实模型（44 次调用/臂），所以没有接进报告入口
#   from evaluation import tier2; tier2.run_tier2(defense="on")

# 环境自检（配置能不能加载、Milvus/嵌入/LLM/重排通不通），只打印非秘密信息
.venv/Scripts/python.exe scripts/preflight.py
```

`report.py` 的退出码：`0` 达标 / `1` 非现行文档被召回（硬门禁）/ `2` 相对基线退步
超过容差 / `3` 该跑的档没跑起来。

## 一条不许绕过的规矩

`tests/test_eval_dataset.py` 变红时，**必须改语料或改标注，不许删用例**。
删掉一条守卫，等于把后面所有 recall 数字的可信度一起删掉。
（同一份语料被改坏而守卫没抓到，是本目录唯一真正的失败模式。）
