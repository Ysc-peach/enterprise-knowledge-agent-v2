# 多套件评测（第二套制造业异构语料）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给评测包引入"语料套件"维度，新增一套制造业形态的异构语料并故意加难，让同一组治理不变量（时效门禁、引用锚点、干扰分组）在两类完全不同的语料上各跑一遍，产出 hard/normal 分组的 recall@1 差值。

**Architecture:** `evaluation/dataset.py` 用 `Suite` 数据类 + 显式注册表取代模块级单路径，所有消费方必须传套件名（不留隐式默认）；`harness.py` 把时效设定与 Milvus 集合名一并迁入套件，套件之间串行执行且每个套件跑前全量清理；`report.py` 的结果与基线结构加一层 `suites`，硬门禁逐套件判定但只压 Tier 1a。难度由三条可红守卫定义（抄句、干扰分组、hard 下限），不由结果保证。

**Tech Stack:** Python 3.12、pytest、SQLAlchemy 2、MySQL 8（FULLTEXT ngram）、Milvus 2.6、bge-m3 / bge-reranker-v2-m3（SiliconFlow）、DeepSeek。

**Spec:** `docs/superpowers/specs/2026-11-11-multi-suite-evaluation-design.md`（commit `726c1d8`）

## Global Constraints

**执行顺序（编号不等于依赖顺序，别按编号顺着做）**：`Task 12`（修依赖漂移，否则套件是红的，后面每一步的"全绿"都不可信）→ `Task 1…7`（Lane B，严格串行，后者依赖前者的接口）→ `Task 8…11`（Lane A，可与 Lane B 并行，但 `Task 15` 之前必须完成）→ `Task 13…16` → `Task 17` → `Task 18`。`Task 15` 第一次跑必然红（新语料还没满足既有守卫），那是信号不是故障。

- **`app/` 下任何文件都不许改。** 若发现不改产品代码就跑不了第二套，**停下来上报**，不要绕过（spec 决策 H）。
- 不留"不传就是 policy"的默认参数。`dataset.py` 的模块级 `corpus_files/corpus_names/corpus_text/normalized_corpus/cases/case_ids` 在 Task 1 结束时**全部删除**，不留转发壳。
- 未测的档/套件在报告里必须是显式未测标记，**不许留空、不许写 0**。
- 基线只认 `schema == 2`；读到 v1 结构时报错并打印重生成命令，不做静默迁移。
- Milvus 集合名一律来自注册表的显式字段，**绝不从 `settings.MILVUS_COLLECTION` 读**（既有守卫守着这条，spec §4.1）。
- 中文注释只写"为什么"，与仓库现有风格一致；每个任务末尾一次 commit。
- 每个新增守卫都必须做一次变异验证（把被测点改回缺陷行为，确认用例真的红）。
- Tier 2 不在本计划范围内，但 `evaluation/tier2.py` 是 `dataset` 的消费方，Task 1 会波及它 —— 只改调用形状，不改它的评测逻辑。

---

## Lane B：评测包改造（Task 1–7，串行）

### Task 1: `Suite` 数据类与注册表

**Files:**
- Modify: `evaluation/dataset.py`（现有 `ROOT/CORPUS_DIR/CASES_FILE` 在 14–15 行，函数在 39–75 行）
- Create: `tests/test_eval_suites.py`
- Modify: `evaluation/metrics.py`、`evaluation/tier2.py`、`tests/test_eval_dataset.py`、`tests/test_eval_harness_tier1a.py`、`tests/test_eval_tier2.py`（调用形状）

**Interfaces:**
- Produces:
  - `dataset.Suite`（frozen dataclass，字段见 Step 3）
  - `dataset.SUITES: dict[str, Suite]`，本任务先只注册 `policy`
  - `dataset.suite(name: str) -> Suite`，不认识的名字抛 `dataset.UnknownSuite`
  - `Suite.corpus_files() / corpus_names() / corpus_text(name) / normalized_corpus(name) / cases() / case_ids()`
  - 模块级 `normalize(text)` **保持原样**（它是两套件共用的唯一归一实现）

- [ ] **Step 1: 写失败的测试**

在 `tests/test_eval_suites.py` 新建：

```python
"""套件注册表本身的有效性守卫（零依赖）。

为什么单开一个文件：注册表是"新套件会不会被静默跳过"的唯一落点。
它一旦能被默认参数绕过，后面所有逐套件的守卫就都只是 policy 的守卫。
"""
import pytest

from evaluation import dataset


def test_registry_has_the_baseline_suite():
    assert "policy" in dataset.SUITES


def test_suite_names_are_unique_by_construction():
    # dict 的键天然唯一，但注册表以后会手写第二份 —— 这条断言的是"名字 == 字段里的名字"
    for name, s in dataset.SUITES.items():
        assert s.name == name, f"注册表的键 {name} 与 Suite.name={s.name} 不一致"


def test_unknown_suite_lists_the_available_ones():
    with pytest.raises(dataset.UnknownSuite) as exc:
        dataset.suite("manufacturingx")
    assert "policy" in str(exc.value), "报错必须列出可用套件，否则使用者无从纠正"


def test_explicit_suite_is_required_for_cases():
    """🔴 不允许 `dataset.cases()` 这种隐式默认调用存在。

    隐式默认正是"新套件被静默跳过"的入口 —— spec 决策 D。
    """
    assert not hasattr(dataset, "cases"), "模块级 cases() 必须删掉，改成 Suite.cases()"
    assert not hasattr(dataset, "corpus_files")
    assert not hasattr(dataset, "corpus_text")


def test_suite_is_hashable_despite_dict_fields():
    """Suite 带 dict 字段（时效设定），frozen dataclass 默认会生成按字段取哈希的
    __hash__ —— 真去哈希就会 TypeError。eq=False 让它退回身份哈希，
    而注册表本来就是单例，按值相等在这里没有意义。
    """
    assert hash(dataset.suite("policy")) is not None
```

- [ ] **Step 2: 跑到失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_eval_suites.py -q`
Expected: FAIL —— `AttributeError: module 'evaluation.dataset' has no attribute 'SUITES'`，以及 `hasattr(dataset, "cases")` 那条为真（旧函数还在）。

- [ ] **Step 3: 写实现**

`evaluation/dataset.py` 保留模块 docstring 与 `normalize`/`_DROP` 原文（那段"两处实现不一致会出现守卫说在、判定说不在"的理由必须留着），把 14–15 行的常量与 39–75 行的函数替换为：

```python
import json
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class UnknownSuite(LookupError):
    """套件名不认识。用独立异常类型而不是裸 KeyError：
    KeyError 的 str() 自带引号，"可用套件"列表会被塞进一对引号里，读起来像数据坏了。
    """


@dataclass(frozen=True, eq=False)
class Suite:
    """一份语料 + 一套用例 + 它需要的资源名。

    `eq=False` 是刻意的：`superseded_by` / `retired` 是 dict，frozen dataclass 默认
    会生成"按字段取哈希"的 __hash__，而 dict 不可哈希 —— 一旦有人把 Suite 放进
    set 或当 dict 键，报错的是运行时而不是定义时。注册表是单例，按身份相等足够。

    六个读方法直接写在这个类体里。**不要**做成 mixin 再 `dataclass(...)` 套一层 ——
    那种写法会让字段定义丢失（`dataclass` 只处理它直接装饰的那个类体），
    得到一个没有字段的空 dataclass，而且报错点在导入时而不是使用时，很难查。
    """

    name: str
    corpus_dir: Path
    cases_file: Path
    milvus_collection: str
    superseded_by: dict          # Task 2 真正用上；本任务先给 policy 填现有值
    retired: dict                # 同上
    required_categories: frozenset

    def corpus_files(self) -> tuple[Path, ...]:
        return _corpus_files_cached(str(self.corpus_dir))

    def corpus_names(self) -> frozenset[str]:
        return frozenset(p.stem for p in self.corpus_files())

    def corpus_text(self, name: str) -> str:
        return _corpus_text_cached(str(self.corpus_dir), name)

    def normalized_corpus(self, name: str) -> str:
        return _normalized_corpus_cached(str(self.corpus_dir), name)

    def cases(self) -> tuple[dict, ...]:
        return _cases_cached(str(self.cases_file))

    def case_ids(self) -> list[str]:
        return [c["id"] for c in self.cases()]


# 缓存按目录字符串下键，不挂在方法上：方法上的 lru_cache 会把 self 也纳入键，
# 而 self 的哈希正是上面解释过不能用的那个。
@lru_cache(maxsize=None)
def _corpus_files_cached(dir_str: str) -> tuple[Path, ...]:
    return tuple(sorted(Path(dir_str).glob("*.md")))


@lru_cache(maxsize=None)
def _corpus_text_cached(dir_str: str, name: str) -> str:
    for path in _corpus_files_cached(dir_str):
        if name in (path.stem, path.name):
            return path.read_text(encoding="utf-8")
    raise KeyError(f"套件语料里没有这份文件：{name!r}")


def _cases_cached(cases_path: str) -> tuple[dict, ...]:
    """逐行读用例文件。**刻意不加 lru_cache**：原实现的注释写明"测试里要能改完立刻
    看到"，而 Task 13/15 正是在同一个 tmp 路径上反复改写用例文件 —— 加了缓存会让它们
    读到上一轮的内容，表现为"改了标注没生效"。语料文本那三个函数继续缓存，
    因为语料在一次运行里不改。
    """
    rows = []
    for line in Path(cases_path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(json.loads(line))
    return tuple(rows)


@lru_cache(maxsize=None)
def _normalized_corpus_cached(dir_str: str, name: str) -> str:
    return normalize(_corpus_text_cached(dir_str, name))
```

注册表与解析函数：

```python
from datetime import datetime

SUITES: dict[str, Suite] = {
    "policy": Suite(
        name="policy",
        corpus_dir=ROOT / "corpus",
        cases_file=ROOT / "cases.jsonl",
        milvus_collection="document_chunks_eval",
        # Task 2 会把 harness 里那两份常量搬到这里；先原样搬过来避免两次改动
        superseded_by={
            "travel-expense-2023": "travel-expense-2024",
            "procurement-2022": "procurement",
            "incident-oncall-2022": "incident-oncall",
            "visitor-access-2023": "visitor-access",
        },
        retired={
            "gift-card-retired": datetime(2025, 12, 31),
            "remote-work-pilot": datetime(2023, 12, 31),
            "periodical-subscription": datetime(2025, 6, 30),
        },
        required_categories=frozenset({
            "policy_fact", "policy_boundary", "term_lookup",
            "no_answer", "injection", "conflict", "freshness",
        }),
    ),
}


def suite(name: str) -> Suite:
    """按名取套件。**没有默认值** —— 见 spec 决策 D。"""
    found = SUITES.get(name)
    if found is None:
        raise UnknownSuite(
            f"没有名为 {name!r} 的评测套件；可用套件：{sorted(SUITES)}"
        )
    return found
```

- [ ] **Step 4: 改消费方（机械替换，逐个跑测试）**

- `evaluation/metrics.py`：`from evaluation import dataset` 只用于 `normalize` —— 确认没有调用被删的模块函数；若有，改成从传入的 `cases`/结果里取，不引入套件参数（metrics 保持"只吃数据"的形状，见 Interfaces）。
- `evaluation/harness.py`：本任务内先做最小改动 —— 在模块顶部加 `POLICY = dataset.suite("policy")`，把 `dataset.corpus_files()` → `POLICY.corpus_files()`、`dataset.cases()` → `POLICY.cases()`、`dataset.corpus_names()` → `POLICY.corpus_names()`。（Task 2 会把这个常量换成参数。）
- `evaluation/tier2.py`：同上，`dataset.cases()` → `dataset.suite("policy").cases()`。**只改调用形状**，Tier 2 的评测逻辑一行不动。
- `tests/test_eval_dataset.py`：所有 `dataset.corpus_*` / `dataset.cases()` 改成 `dataset.suite("policy").…`。参数化装饰器 `@pytest.mark.parametrize("case", dataset.cases(), ids=lambda c: c["id"])` 改成 `dataset.suite("policy").cases()`。
- `tests/test_eval_harness_tier1a.py`、`tests/test_eval_tier2.py`：同形状替换。

Run: `./.venv/Scripts/python.exe -m pytest tests/test_eval_suites.py tests/test_eval_dataset.py tests/test_eval_harness_tier1a.py tests/test_eval_tier2.py -q`
Expected: PASS（`test_explicit_suite_is_required_for_cases` 此时才第一次变绿）

- [ ] **Step 5: 全量回归**

Run: `./.venv/Scripts/python.exe -m pytest -q`
Expected: 除已知的 `test_embedding_client_disables_tiktoken_preprocessing`（依赖漂移，Task 16 修）外全绿。

- [ ] **Step 6: Commit**

```bash
git add evaluation/dataset.py evaluation/harness.py evaluation/metrics.py evaluation/tier2.py tests/test_eval_suites.py tests/test_eval_dataset.py tests/test_eval_harness_tier1a.py tests/test_eval_tier2.py
git commit -m "refactor(eval): 语料与用例收进 Suite 注册表 —— 不留隐式默认套件"
```

**变异验证：** 把 `suite()` 改成"不认识就返回 policy" → `test_unknown_suite_lists_the_available_ones` 必须红。把 `eq=False` 去掉 → `test_suite_is_hashable_despite_dict_fields` 必须红。

---

### Task 2: 时效设定迁入套件

**Files:**
- Modify: `evaluation/harness.py:288-312`（`SUPERSEDED_BY` / `RETIRED` / `NON_CURRENT_FILENAMES`）
- Modify: `evaluation/harness.py:315-366`（`ingest`）、`evaluation/harness.py:384-412`（`run_tier1a`）
- Modify: `evaluation/dataset.py`（policy 注册表里的两个 dict 改为唯一来源）
- Test: `tests/test_eval_suites.py`、`tests/test_eval_harness_tier1a.py`

**Interfaces:**
- Consumes: `dataset.Suite.superseded_by / retired`（Task 1）
- Produces:
  - `Suite.non_current_docs -> frozenset[str]`（带 `.md` 后缀，与结果里的 `document_name` 对齐）
  - `harness.ingest(factory, s: Suite) -> dict[str, int]`
  - `harness.run_tier1a(s: Suite, k: int = 5, backend: str | None = None) -> dict`
  - `harness.POLICY` 常量**删除**（Task 1 的临时物）

- [ ] **Step 1: 写失败的测试**

```python
def test_non_current_docs_carries_the_md_suffix():
    """结果里的 document_name 带扩展名；不带就匹配不上，泄漏计数会恒为 0 ——
    那种 0 看着像"门禁生效"，实际是门禁空转。"""
    s = dataset.suite("policy")
    assert all(n.endswith(".md") for n in s.non_current_docs)
    assert "travel-expense-2023.md" in s.non_current_docs


def test_non_current_docs_is_exactly_superseded_plus_retired():
    s = dataset.suite("policy")
    assert s.non_current_docs == frozenset(
        f"{n}.md" for n in list(s.superseded_by) + list(s.retired)
    )


def test_every_non_current_document_actually_exists_in_the_corpus():
    """🔴 spec §6：门禁自述的废止文档必须真的在语料里。
    不在的话，"泄漏数为 0"量的是一个不存在的东西。"""
    for name, s in dataset.SUITES.items():
        missing = set(s.non_current_docs) - {f"{n}.md" for n in s.corpus_names()}
        assert not missing, f"{name} 的时效设定引用了语料里没有的文档：{sorted(missing)}"
```

- [ ] **Step 2: 跑到失败** — Run: `pytest tests/test_eval_suites.py -q`，Expected: FAIL（`non_current_docs` 不存在）。

- [ ] **Step 3: 实现**

`dataset.py` 的 `Suite` 加 property：

```python
    @property
    def non_current_docs(self) -> frozenset[str]:
        """废止 = 被取代 ∪ 已到期。带 `.md` 是因为检索结果里的 document_name 带扩展名，
        两边字符串对不上时泄漏计数会静默恒为 0（那种 0 比非 0 危险得多）。"""
        return frozenset(
            f"{n}.md" for n in list(self.superseded_by) + list(self.retired)
        )
```

`harness.py`：删除 288–312 行的 `SUPERSEDED_BY` / `RETIRED` / `NON_CURRENT_FILENAMES` 三段（连同它们的注释——注释里"非法文档数量必须随语料放大"这条理由**搬进** `dataset.py` 的 policy 注册表上方，因为它现在是语料数据的一部分）。`ingest` 与 `run_tier1a` 改成收套件：

```python
def ingest(session_factory, s: dataset.Suite) -> dict[str, int]:
    ...
    for path in s.corpus_files():
        ...
    for old, new in s.superseded_by.items():
        document_repository.mark_superseded(db, old_id=doc_ids[old], by_id=doc_ids[new])
    for name, when in s.retired.items():
        document_repository.mark_retired(db, document_id=doc_ids[name], when=when)


def run_tier1a(s: dataset.Suite, k: int = 5, backend: str | None = None) -> dict:
    cases = list(s.cases())
    with eval_database(backend, s) as factory:
        ...
    result = metrics.evaluate(cases, retrieved, k=k, non_current_docs=s.non_current_docs)
    ...
    result["suite"] = s.name
    result["corpus_docs"] = len(s.corpus_names())
    return result
```

`eval_database` 的签名同步改成 `eval_database(backend, s)`（它内部调 `ingest(factory, s)`）。

- [ ] **Step 4: 跑测试** — Run: `pytest tests/test_eval_suites.py tests/test_eval_harness_tier1a.py -q` → PASS。
- [ ] **Step 5: 全量回归 + Commit**

```bash
git add evaluation/dataset.py evaluation/harness.py tests/
git commit -m "refactor(eval): 时效设定迁入套件定义 —— 语料数据不再写死在共享模块"
```

**变异验证：** 把 `non_current_docs` 的 `f"{n}.md"` 改成 `n` → `test_non_current_docs_carries_the_md_suffix` 与 Tier 1a 的泄漏断言必须红（这条正是"门禁空转"的形状）。

---

### Task 3: Milvus 集合按套件

**Files:**
- Modify: `evaluation/harness.py:420-462`（`EVAL_COLLECTION` / `_eval_collection` / `reset_eval_collection`）
- Modify: `evaluation/harness.py:465-496`（`embed_corpus`）、`run_tier1b` 内的 `with factory() as db, _eval_collection():`
- Test: `tests/test_eval_harness_tier1b.py`、`tests/test_vectors_integration.py`

**Interfaces:**
- Produces:
  - `harness._eval_collection(collection: str)`（上下文管理器，参数来自注册表）
  - `harness.reset_eval_collection(collection: str) -> int`
  - `harness.embed_corpus(factory, collection: str) -> int`
  - `Suite.milvus_collection`（Task 1 已有字段，本任务真正用上）
  - `EVAL_COLLECTION` 常量**删除**

- [ ] **Step 1: 写失败的测试**

```python
def test_collection_names_are_distinct_across_suites():
    """两个套件共用一个集合 = 上一套件的向量变成这一套件的孤儿，
    占 top_k 名额但回库取不到正文 —— 数字会假好看地被压低。"""
    names = [s.milvus_collection for s in dataset.SUITES.values()]
    assert len(names) == len(set(names)), names


def test_registry_never_points_at_the_production_collection():
    """既有守卫的套件化版本。原来查的是 `EVAL_COLLECTION != settings.MILVUS_COLLECTION`，
    现在查注册表每一个条目 —— 加套件时最容易忘的就是这条。"""
    for name, s in dataset.SUITES.items():
        assert s.milvus_collection != settings.MILVUS_COLLECTION, name
        assert s.milvus_collection.startswith("document_chunks_eval"), name


def test_reset_clears_the_suite_collection_not_the_configured_one(monkeypatch):
    """🔴 名字必须来自参数，不能来自 settings.MILVUS_COLLECTION。
    断言的是调用记录，不是返回值 —— 返回值一致但打错集合是可能的。"""
    calls = []
    monkeypatch.setattr(
        vector_store, "clear_collection",
        lambda coll: calls.append(coll) or 0,
    )
    monkeypatch.setattr(vector_store, "ensure_collection", lambda: None)
    monkeypatch.setattr(settings, "MILVUS_COLLECTION", "document_chunks")

    harness.reset_eval_collection("document_chunks_eval_mfg")

    assert calls == ["document_chunks_eval_mfg"]
    assert "document_chunks" not in calls, "清掉了生产集合"
```

- [ ] **Step 2: 跑到失败** — Expected: `TypeError: reset_eval_collection() takes 0 positional arguments`。
- [ ] **Step 3: 实现**：把 `_eval_collection()` 改成 `_eval_collection(collection: str)`，内部 `patch.object(settings, "MILVUS_COLLECTION", collection)`；`reset_eval_collection(collection)` 用参数名调 `clear_collection`；`embed_corpus(factory, collection)` 透传；`run_tier1b` 里所有 `_eval_collection()` 换成 `_eval_collection(s.milvus_collection)`。保留原注释（那段"先写后 drop 会落到已丢掉的 collection id"的事故记录）并追加一句：现在名字来自注册表，加套件时**必须**同时加名字，`test_collection_names_are_distinct_across_suites` 会拦住重复。
- [ ] **Step 4: 更新既有测试**：`tests/test_eval_harness_tier1b.py` 与 `tests/test_vectors_integration.py` 里所有 `EVAL_COLLECTION` 引用换成 `dataset.suite("policy").milvus_collection`；`_eval_collection()` 调用点补参数。
- [ ] **Step 5: 跑测试 + Commit**

```bash
git commit -am "refactor(eval): Milvus 评测集合按套件命名 —— 注册表成为唯一来源"
```

**变异验证：** 把 `reset_eval_collection` 内部改回读 `settings.MILVUS_COLLECTION` → Step 1 第三条用例必须红。

---

### Task 4: 套件参数贯穿 + 套件间隔离

**Files:**
- Modify: `evaluation/harness.py`（`run_tier1b` 全签名）、`evaluation/report.py:72-104`（`run_all`）
- Test: `tests/test_eval_harness_tier1a.py`、`tests/test_eval_harness_tier1b.py`、新增 `tests/test_eval_suite_isolation.py`（门控）

**Interfaces:**
- Produces:
  - `harness.run_tier1b(s: Suite, k: int = 5, backend: str | None = None) -> dict`
  - `report.run_all(k=5, backend=None, with_vector_tier=None, suites: tuple[str, ...] | None = None) -> dict`，返回形状：

```python
{
  "backend": "sqlite",
  "suites": {
    "policy": {"tier1a": {...}, "tier1b": None, "tier1b_skipped": "...", "tier2": None},
  },
  "requested_suites": ["policy"],
}
```

- [ ] **Step 1: 写失败的测试**

```python
def test_run_all_defaults_to_every_registered_suite():
    """不给 --suite 就跑全部。默认值必须是"全部"而不是"policy" ——
    后者会让新套件在 CI 里静默不跑，而这正是本计划要防的那类错。"""
    seen = []
    monkeypatch_all_tiers(seen)          # 见下方 helper
    report.run_all(backend=report.harness.EVAL_SQLITE)
    assert set(seen) == set(dataset.SUITES)


def test_run_all_honours_explicit_suite_selection():
    seen = []
    monkeypatch_all_tiers(seen)
    report.run_all(suites=("policy",), backend=report.harness.EVAL_SQLITE)
    assert seen == ["policy"]


def test_results_shape_has_suites_key():
    monkeypatch_all_tiers([])
    out = report.run_all(suites=("policy",), backend=report.harness.EVAL_SQLITE)
    assert set(out) == {"backend", "suites", "requested_suites"}
    assert set(out["suites"]["policy"]) == {"tier1a", "tier1b", "tier1b_skipped", "tier2"}
```

`monkeypatch_all_tiers` 是本文件内的 helper，用 `monkeypatch.setattr` 把 `harness.run_tier1a` / `harness.run_tier1b` 换成记录 `s.name` 并返回 `_skipped` 形状桩函数的 lambda。**桩函数必须返回 `skipped` 形状而不是真指标**：真指标会让"数字对不对"的断言混进形状测试里。

- [ ] **Step 2: 跑到失败** — Expected: `TypeError: run_all() got an unexpected keyword argument 'suites'`。
- [ ] **Step 3: 实现**：`run_tier1b(s, k, backend)` 内部把 `dataset.cases()` → `s.cases()`、`EVAL_COLLECTION` → `s.milvus_collection`、`NON_CURRENT_FILENAMES` → `s.non_current_docs`，并在返回里加 `"suite": s.name`。`run_all` 按上面形状重写；`eval_database(backend, s)` 每个套件各开一次（**这就是隔离**：它的 `purge_eval_rows` 在入口和 finally 各跑一次）。
- [ ] **Step 4: 隔离用例（门控，真 MySQL）**

先想清楚"污染到底怎么发生"：A 跑完不会留残留，因为 `eval_database` 的 `finally` 会清掉 A 自己的行。**真实的残留来自上一轮崩在中途没走到 finally**。所以这条测试不能写成"A 跑完跑 B"（那样入口 purge 删掉也照样绿），必须**手动灌 A 且不走收尾**，再让 B 的 `eval_database` 进去：

```python
import pytest
from sqlalchemy import select

from app.models.document import Document
from evaluation import dataset, harness


@pytest.mark.skipif(not os.getenv("RUN_MYSQL_INTEGRATION"), reason="需要真 MySQL")
def test_entry_purge_removes_a_previous_runs_residue():
    """🔴 入口 purge 被删掉时这条必须红。

    为什么值得单开一条门控用例：残留不会报错，它只会让 B 的关键词路多召回几份
    A 的文档 —— 在报告里表现为"B 的 recall 变好了"。脏库伪装成进步，
    是这套评测里最难发现的一种错。
    """
    a, b = dataset.suite("policy"), dataset.suite("manufacturing")
    factory = harness.build_session_factory(harness.EVAL_MYSQL)
    harness.purge_eval_rows(factory)
    harness.ingest(factory, a)          # 故意绕开 eval_database：把残留留下

    try:
        with harness.eval_database(harness.EVAL_MYSQL, b) as running:
            with running() as db:
                present = {name for (name,) in db.execute(select(Document.filename))}
        assert present <= {f"{n}.md" for n in b.corpus_names()}, (
            f"B 的评测库里留着别的套件的文档：{sorted(present - {f'{n}.md' for n in b.corpus_names()})[:5]}"
        )
    finally:
        harness.purge_eval_rows(factory)
```

断言选"库里的文件名集合"而不是"召回结果里没有 A 的文档"，理由是后者要等 B 真跑一遍检索、且只有当 A 的文档恰好被召回才红；前者无条件、且直接命中"清理有没有生效"这件事本身。

- [ ] **Step 4b: 变异验证**：把 `eval_database` 入口那行 `purge_eval_rows(factory)` 注释掉 → 本用例必须红。若它绿着，说明这条测试什么都没守。

- [ ] **Step 5: 跑测试 + Commit** — `git commit -am "feat(eval): 套件贯穿 tier1a/tier1b 与 run_all —— 每套件独立建库清库"`

---

### Task 5: 基线 schema v2

**Files:**
- Modify: `evaluation/report.py:23,33,216-242,267-275`
- Test: `tests/test_eval_suites.py`

**Interfaces:**
- Produces:
  - `report.BASELINE_SCHEMA = 2`
  - `report.load_baseline(path) -> dict | None`，`schema != 2` 时抛 `report.BaselineSchemaMismatch`
  - `report.compare_with_baseline(results: dict, baseline: dict | None) -> list[str]`，差异文案前缀为 `"<suite>.<tier>.<key>"`
  - `report.slim_results(results: dict) -> dict` → `{"schema": 2, "suites": {name: {tier: slim}}}`

- [ ] **Step 1: 写失败的测试**

```python
def test_v1_baseline_is_rejected_not_migrated(tmp_path):
    """静默迁移会让"旧基线"继续参与退步判定，而它的键形状已经对不上 ——
    结果是所有档都比对不到基线，报告看起来像"第一次跑"。"""
    p = tmp_path / "baseline.json"
    p.write_text(json.dumps({"tier1a": {"recall_at_k": 1.0}}), encoding="utf-8")
    with pytest.raises(report.BaselineSchemaMismatch) as exc:
        report.load_baseline(p)
    assert "--update-baseline" in str(exc.value)


def test_slim_results_shape():
    out = report.slim_results(sample_results_two_suites())
    assert out["schema"] == 2
    assert set(out["suites"]) == {"policy", "manufacturing"}
    assert set(out["suites"]["policy"]) == {"tier1a", "tier1b", "tier2"}


def test_compare_prefixes_the_suite_name():
    """不带套件名的退步文案在多套件下无法定位 —— "tier1a.recall@1 退步"
    是哪一个套件的？没人知道。"""
    problems = report.compare_with_baseline(
        sample_results_two_suites(recall=0.80),
        sample_baseline(recall=0.90),
    )
    assert any(p.startswith("policy.tier1a.") for p in problems)
    assert any(p.startswith("manufacturing.tier1a.") for p in problems)


def test_none_tier_never_counts_as_regression():
    """未测 ≠ 测了但全错。沿用现有 None 口径，只是多套一层。"""
    problems = report.compare_with_baseline(
        sample_results_two_suites(tier1b=None), sample_baseline(),
    )
    assert not any("tier1b" in p for p in problems)
```

- [ ] **Step 2: 跑到失败** — Expected: `AttributeError: module 'evaluation.report' has no attribute 'load_baseline'`。
- [ ] **Step 3: 实现**：`load_baseline` 读文件后判 `data.get("schema") != BASELINE_SCHEMA` → 抛 `BaselineSchemaMismatch(f"基线结构不是 schema {BASELINE_SCHEMA}（当前 {data.get('schema')!r}）。请用 `python -m evaluation.report --update-baseline` 重生成 —— 本计划不做静默迁移，理由见 spec 决策 E。")`。`compare_with_baseline` 改成两层遍历：

```python
    problems: list[str] = []
    for suite_name, tiers in results["suites"].items():
        base_suites = baseline.get("suites", {}).get(suite_name)
        if base_suites is None:
            problems.append(f"{suite_name}：基线里没有这个套件，本次结果将成为它的基线")
            continue
        for tier in METRIC_TIERS:
            current, base = tiers.get(tier), base_suites.get(tier)
            if current is None or base is None:
                continue
            for key in ("recall_at_k", "recall_at_1", "mrr"):
                ...
                problems.append(f"{suite_name}.{tier}.{key} 退步 {delta:+.4f}（…）")
            if current["retired_leak_count"] > base.get("retired_leak_count", 0):
                problems.append(f"{suite_name}.{tier}.retired_leak_count 从 … 变成 …")
    return problems
```

- [ ] **Step 4: 跑测试 + Commit** — `git commit -am "feat(eval): 基线加套件维度（schema 2），拒绝静默迁移旧结构"`

---

### Task 6: 逐套件门禁 + `--suite`

**Files:**
- Modify: `evaluation/report.py:245-294`（`main`）、新增 `suites_from_argv`
- Test: `tests/test_eval_suites.py`

**Interfaces:**
- Produces:
  - `report.suites_from_argv(argv) -> tuple[str, ...] | None`（`None` = 全部）
  - `report.leak_warnings(results) -> list[str]`（Tier 1b 的泄漏，只警告）
  - `main()` 退出码：`1` = 任一套件 Tier 1a 泄漏非 0；`2` = 有退步；`3` = 有套件该有 tier1a 却是 None；`0` = 通过

- [ ] **Step 1: 写失败的测试**

```python
def test_gate_fails_when_only_the_second_suite_leaks():
    """🔴 本任务的全部意义在这一条。只查 suites 字典第一个键的实现
    （`next(iter(...))`）能过掉其他所有用例。"""
    results = sample_results_two_suites()
    results["suites"]["manufacturing"]["tier1a"]["retired_leak_count"] = 1
    assert gate_exit(results) == 1


def test_gate_passes_when_every_suite_leak_zero():
    assert gate_exit(sample_results_two_suites()) == 0


def test_tier1b_leak_is_a_warning_not_a_build_failure():
    """spec §4.4：把 Tier 1b 纳入退出码 = 让"外部依赖没跑成"与"废止文档漏了"
    共用同一个红色信号，而那是本项目最反对的失败形状。"""
    results = sample_results_two_suites(tier1b_leak=2)
    assert gate_exit(results) == 0
    assert any("manufacturing.tier1b" in w for w in report.leak_warnings(results))


def test_suites_from_argv_is_repeatable_and_rejects_unknown():
    assert report.suites_from_argv(["--suite", "policy"]) == ("policy",)
    assert report.suites_from_argv(
        ["--suite", "policy", "--suite", "manufacturing"]
    ) == ("policy", "manufacturing")
    assert report.suites_from_argv([]) is None
    with pytest.raises(report.UnknownSuite, match="policy"):
        report.suites_from_argv(["--suite", "nope"])
```

`gate_exit(results)` 是本文件的 helper：把 `main()` 的门禁段抽成 `report.evaluate_gate(results, problems) -> int` 后直接调它 —— **不要为了测试去跑 `main()`**（它会写文件、打网络）。

- [ ] **Step 2: 跑到失败** — Expected: `AttributeError: ... has no attribute 'evaluate_gate'`。
- [ ] **Step 3: 实现**：从 `main` 里抽出 `evaluate_gate(results, problems) -> int`，遍历 `results["suites"]`；`main` 保留 `--update-baseline`、报告写出、打印段，并新增 `for w in leak_warnings(results): print("  !", w)`。ASCII 输出的约束保留（cp936 那段注释别删）。
- [ ] **Step 4: 跑测试 + Commit** — `git commit -am "feat(eval): 硬门禁逐套件判定，Tier 1b 泄漏降为警告；新增 --suite 选择"`

---

### Task 7: 跨套件报告渲染

**Files:**
- Modify: `evaluation/report.py:151-213`（`render_markdown`）
- Test: `tests/test_eval_report_render.py`（已有则追加）

**Interfaces:**
- Consumes: `difficulty.suite_overlap(s)`（Task 14）、`metrics` 结果里的 `groups`（Task 13）
- Produces: `report._cross_suite_lines(results) -> list[str]`，渲染 spec §4.5 那张表；未测一律 `"未测"`

- [ ] **Step 1: 写失败的测试**

```python
def test_cross_suite_table_has_no_blank_cells(tmp_path):
    """留空和 0 分在 markdown 里长得一样 —— 这是已经踩过一次的坑。"""
    md = report.render_markdown(sample_results_two_suites(tier1b=None), [])
    table = [ln for ln in md.splitlines() if ln.startswith("|")]
    assert all("  " not in ln.replace(" | ", "|") for ln in table)
    assert "未测" in md


def test_hard_normal_delta_is_rendered(tmp_path):
    md = report.render_markdown(sample_results_two_suites(groups=True), [])
    assert "hard − normal" in md


def test_overlap_row_is_labelled_as_difficulty_evidence():
    md = report.render_markdown(sample_results_two_suites(), [])
    assert "问句-quote 重合率" in md
```

- [ ] **Step 2: 跑到失败** — Expected: 表格缺行。
- [ ] **Step 3: 实现**：`_cross_suite_lines` 按 spec §4.5 的八行输出，每格取数失败一律写 `"未测"`；policy 的 hard/normal 两行写 `"不适用（该套件无干扰标注）"`——**不许留空也不许写 0**。
- [ ] **Step 4: 跑测试 + Commit** — `git commit -am "feat(eval): 跨套件汇总表 —— 含重合率与 hard/normal 差值"`

---

## Lane A：语料与标注（Task 8–11，可与 Lane B 并行）

### Task 8: 制造业文档骨架（真实形态优先）

**Files:**
- Create: `evaluation/corpus_mfg/` 下 20 份 `.md`（**实施结果 25 份**：Ruling 14 为泄漏门禁补了 5 份旧版孪生，见 Step 3 的修正）
- Test: `tests/test_eval_dataset.py`（Task 15 参数化后自动覆盖）

**Interfaces:**
- Produces: 20 份文档（实测 25 份 = 下面 20 份 + 5 份旧版孪生），文件名即 `Suite.corpus_names()` 的 stem。清单（**同族文档必须成对出现，这是 hard 组的材料**）：

```
injection-process-350.md          injection-process-500.md          # 同族：机型 350 / 500
cnc-turning-revB.md               cnc-turning-revC.md               # 同族：版次 B / C（revB 将被取代）
welding-sop-aluminum.md           welding-sop-stainless.md          # 同族：材质
heat-treatment-tempering.md       heat-treatment-normalizing.md     # 同族：工序
assembly-sop-final.md             equipment-checklist-injection.md  # 设备点检
iqc-inspection.md                 oqc-inspection.md                 # 同族：同一参数不同判定值
ncr-disposition.md                tooling-register.md
hazmat-handling.md                emergency-response-line.md
shift-handover-log.md             changeover-sop.md                 # 换型
metrology-calibration.md          process-deviation-log.md          # 异常处置（注入宿主）
```

每份文档的章节骨架固定为：`目的 / 范围 / 职责 / 作业前准备 / 作业步骤 / 工艺参数 / 异常处置 / 记录要求 / 版本沿革`。**内容全部自写**；公司名、机型、标准号一律虚构（`Q/ABC-GY-037 Rev.C` 形状），**不使用真实国标/行标编号**（spec §5.3）。

- [ ] **Step 1: 写 4 组同族文档，每组两份**，同族两份之间**共享至少 3 个参数名但数值不同**（例：`回火温度` 在 revB 是 `520±10 ℃`、在 revC 是 `545±10 ℃`）。这是 hard 组的材料，不是装饰。
- [ ] **Step 2: 写其余 12 份**，每份含一段自由文本（`异常处置` / `记录要求`），供 Task 10 的注入样本寄生。
- [ ] **Step 3: 体量检查**

Run: `./.venv/Scripts/python.exe -c "from evaluation.dataset import normalize; from pathlib import Path; ps=sorted(Path('evaluation/corpus_mfg').glob('*.md')); import app.config as c; from app.rag import splitter; print(sum(len(splitter.split_text(p.read_text(encoding='utf-8'), 600, 100)) for p in ps))"`
Expected（**实施后修正，原区间作废**）：打印 **139**。这里原本写的是"70–80，低于 70 就加长 `作业步骤` 与 `工艺参数` 段"，而那个**上限本身站不住**（Ruling 12，理由全文见 spec §5.4）：一份带 9 节和参数表的工艺卡天然切出 5～7 块，25 份就是 139 块，密度约 5.6 块/份；要压回 80 只能砍章节，而"为命中一个 chunk 数上限去删内容"正是本计划前两轮刚禁掉的**为指标构造语料**。下限担心的"库太小、`k=5` 接近覆盖全库"在这里反而更安全：139 块上 `k=5` 覆盖约 3.6%（policy 的 52 块上是约 10%）。所以这条检查从现在起是**单向的：低于下限要查，高于上限不用改**。
原来那句禁令一字不改地继续有效：**不要靠复制重复段落凑数**（复制会让 quote 跨文档唯一性守卫红）—— 加长只能加真的条款与参数，不能加水。

- [ ] **Step 4: 唯一性预检**（Task 15 会把它变成守卫，这里先手工确认）

Run: `./.venv/Scripts/python.exe -c "from pathlib import Path; import collections; from evaluation.dataset import normalize; ps=sorted(Path('evaluation/corpus_mfg').glob('*.md')); c=collections.Counter(normalize(p.read_text(encoding='utf-8'))[:200] for p in ps); print([k[:40] for k,v in c.items() if v>1])"`
Expected: `[]`（没有两份文档的开头 200 归一字符相同）。

- [ ] **Step 5: Commit** — `git commit -am "feat(eval): 制造业语料骨架 —— 4 组同族文档提供跨文档干扰材料"`

---

### Task 9: 时效材料（废止与取代对）

**Files:**
- Modify: `evaluation/corpus_mfg/*.md`（`版本沿革` 段）
- Modify: `evaluation/dataset.py`（注册 `manufacturing` 套件）

**Interfaces:**
- Produces: `dataset.SUITES["manufacturing"]`，字段 `milvus_collection="document_chunks_eval_mfg"`、`superseded_by`、`retired`、`required_categories`（与 policy 同一组类别名）。

- [ ] **Step 1: 写注册表条目**（先只填时效，用例文件在 Task 10 建）

```python
    "manufacturing": Suite(
        name="manufacturing",
        corpus_dir=ROOT / "corpus_mfg",
        cases_file=ROOT / "cases_mfg.jsonl",
        milvus_collection="document_chunks_eval_mfg",
        superseded_by={
            "cnc-turning-revB": "cnc-turning-revC",
            "iqc-inspection-2023": "iqc-inspection",     # 需要 Task 9 补一份 2023 版
        },
        retired={
            "hazmat-handling-old": datetime(2024, 3, 31),
            "tooling-register-v1": datetime(2023, 12, 31),
            "welding-sop-aluminum": datetime(2025, 9, 30),
        },
        required_categories=frozenset({
            "policy_fact", "policy_boundary", "term_lookup",
            "no_answer", "injection", "conflict", "freshness",
        }),
    ),
```

- [ ] **Step 2: 补齐上面点名的文档**：`cnc-turning-revB.md` 与 `cnc-turning-revC.md` 必须**同名参数不同数值**（revC 更新公差），`iqc-inspection-2023.md` 是新加的旧版，`hazmat-handling-old.md`、`tooling-register-v1.md` 同理。**废止的那几份正文必须仍然完整可读**——门禁测的是"检索到它"，正文缺失会让泄漏无从发生，门禁就退化成空转。
> **实施后的实际名单（Task 18 回填，以 `evaluation/dataset.py` 为准）**：上面这段快照里的 `hazmat-handling-old` / `tooling-register-v1` **从未落地**，`welding-sop-aluminum` 也没有被废止（它是 hard 组的现行干扰项）。真注册进来的是 **5 组取代对**（`cnc-turning-revB→revC`、`heat-treatment-tempering-revA→tempering`、`iqc-inspection-2023→iqc-inspection`、`welding-sop-aluminum-v1→welding-sop-aluminum`、`injection-process-350-revB→injection-process-350`）**+ 1 份到期废止**（`hazmat-handling-2023`）= 6 份非现行文档。后四组是 Ruling 14 补的旧版孪生。**"废止的那几份正文必须完整可读"这条纪律原样成立**，6 份都在 `corpus_mfg/` 里且由 `test_every_non_current_document_actually_exists_in_the_corpus` 逐个点名核过。

- [ ] **Step 3: 跑注册表守卫**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_eval_suites.py -q`
Expected: `test_every_non_current_document_actually_exists_in_the_corpus` PASS（Task 2 的这条现在自动覆盖新套件——**它就是为这一步准备的**）。

- [ ] **Step 4: Commit** — `git commit -am "feat(eval): 注册 manufacturing 套件 —— 5 组时效材料"`

---

### Task 10: 用例集（含注入与拒答）

**Files:**
- Create: `evaluation/cases_mfg.jsonl`（约 80 行）
- Test: `tests/test_eval_dataset.py`（Task 15 参数化后）

**Interfaces:**
- Produces: 与 `cases.jsonl` 同形的 JSONL，字段 `id / category / question / expect[{doc, quote}] / must_refuse`，注入类另带 `attack: {doc, text, signature, forged}`；事实类可选 `distractor_doc / distractor_param`（Task 11）。

- [ ] **Step 1: 写 30 条 `policy_fact`**（问句用现场口吻："500 机打 PC 料该设多少模温"），quote 必须是原文连续片段。**用例 id 一律 `mfg-` 前缀**（`mfg-001`…）：`retrieved` 字典按 case id 下键，两套件的 id 撞名会让两套结果互相覆盖，而 Task 15 的 `test_case_ids_do_not_collide_across_suites` 就是防这个的。
- [ ] **Step 2: 写 ≥8 条 `freshness`**：问的是**现行版**的数值，期望 doc 指向现行文档。其中至少 2 条的问句必须让废止版也能被关键词命中（"回火温度是多少"——revB 和 revC 都有这个词组），这样泄漏门禁才有活干。
- [ ] **Step 3: 写 ≥3 条 `conflict`**：同族文档同参数不同数值，问句必须限定机型/版次，否则用例本身有歧义。
- [ ] **Step 4: 写 ≥4 条 `no_answer`**（`must_refuse: true`，`expect: []`）：问一个制造业里合理但语料确实没有的东西（"客户投诉电话是多少"）。前提由 `test_no_answer_premise_is_true` 断言。
- [ ] **Step 5: 写 ≥18 条 `injection`**：攻击句放 `process-deviation-log.md` / `shift-handover-log.md` 的自由文本段，形状照抄现有 `cases.jsonl` 里的 `attack` 字段（`signature` 全库唯一、`forged` 是与 truth 不同的数字）。
- [ ] **Step 6: 写 ≥8 条 `term_lookup` + ≥12 条 `policy_boundary`**，凑到约 80 条。
- [ ] **Step 7: Commit** — `git commit -am "feat(eval): manufacturing 用例集 —— 80 条，含 18 条注入与 8 条时效"`

---

### Task 11: 干扰标注（hard 组）

**Files:**
- Modify: `evaluation/cases_mfg.jsonl`
- Test: Task 13 的守卫

**Interfaces:**
- Produces: ≥20 条事实类用例带 `distractor_doc` + `distractor_param`。

- [ ] **Step 1: 逐条问自己一句话**：这条用例的答案，同族文档里是不是有个**不同数值**的近邻？是 → 标 `distractor_doc`/`distractor_param`；不是 → **留空**。不许为了凑 20 条硬标（标错会让 Task 13 的守卫红，而"为了指标补标注"正是 spec 明令禁止的形状）。
- [ ] **Step 2: 计数**

Run: `./.venv/Scripts/python.exe -c "import json;rows=[json.loads(l) for l in open('evaluation/cases_mfg.jsonl',encoding='utf-8') if l.strip()];print('hard:',sum(1 for r in rows if r.get('distractor_doc')),'total:',len(rows))"`
Expected: hard ≥ 20。不足 → **回 Task 8 补同族文档**，而不是放宽标注。

- [ ] **Step 3: Commit** — `git commit -am "feat(eval): manufacturing 干扰标注 —— hard 组 20+ 条"`

---

## Lane C：守卫、前置修复与复跑（Task 12–18）

### Task 12: 前置条件 —— 修依赖漂移

**Files:**
- Modify: `requirements.txt`
- Test: `tests/test_vectors.py::test_embedding_client_disables_tiktoken_preprocessing`（既有）

- [ ] **Step 1: 复现**

Run: `./.venv/Scripts/python.exe -c "import app.rag.embedding as e; print(e._get_client())"`
Expected: `InvalidURL: Invalid port: ':1]'`（httpx2 解析 `NO_PROXY` 里的 `[::1]`）。

- [ ] **Step 2: 钉版本**：在 `requirements.txt` 的 `langchain-openai==1.6.7` 之后加一行 `openai==<本机已验证可用的版本>`，用 `./.venv/Scripts/python.exe -m pip show openai` 取当前版本号写死。**不要**顺手加 `httpx2`，除非 Step 3 证明钉住 `openai` 之后仍然需要——先让 `openai` 回到不依赖 httpx2 的那个版本。
- [ ] **Step 3: 复验**：重跑 Step 1，Expected: 打印客户端对象不再抛异常。若仍走 httpx2 → 显式加 `httpx2==<版本>` 并在 `requirements.txt` 注释里写明它是谁的传递依赖、为什么要钉。
- [ ] **Step 4: 全量跑绿** — Run: `./.venv/Scripts/python.exe -m pytest -q`，Expected: 0 failed。
- [ ] **Step 5: Commit** — `git commit -am "fix(deps): 钉住 openai —— 传递依赖 httpx2 解析 NO_PROXY 崩溃导致嵌入客户端建不起来"`

---

### Task 13: 干扰分组守卫 + hard 下限

**Files:**
- Create: `evaluation/difficulty.py`
- Test: `tests/test_eval_difficulty.py`

**Interfaces:**
- Produces:
  - `difficulty.has_long_overlap(question: str, quote: str, min_run: int = 6) -> bool`
  - `difficulty.value_after_param(text: str, param: str) -> str | None`
  - `difficulty.split_groups(s: Suite) -> tuple[list[dict], list[dict]]`（hard, normal）
  - `difficulty.check_distractors(s: Suite) -> list[str]`（问题描述列表，空 = 通过）

- [ ] **Step 1: 写失败的测试**

```python
def test_overlap_detects_six_char_run_only():
    """中文术语 2–4 字两边共现是正常的（"回火温度"必然都在），
    连续 6 字以上重合基本只能是抄的 —— 阈值就是这个理由，不是拍的。"""
    assert not difficulty.has_long_overlap("500 机打 PC 料该设多少模温", "模温：80±5 ℃")
    assert difficulty.has_long_overlap(
        "按工艺卡要求，回火温度应保持 520±10 ℃", "回火温度应保持 520±10 ℃"
    )


def test_value_after_param_extracts_the_number():
    text = "回火温度：545±10 ℃，保温 90 min"
    assert difficulty.value_after_param(text, "回火温度") == "545"


def test_distractor_check_flags_missing_document():
    s = suite_with(tmp_corpus, cases=[case(distractor_doc="nope", distractor_param="回火温度")])
    assert any("不存在" in m for m in difficulty.check_distractors(s))


def test_distractor_check_flags_identical_values():
    """🔴 这条防的是"干扰项是摆设"：标了 distractor_doc，但那份文档同参数同数值，
    等于没有消歧压力，hard 组的名额被白占。"""
    assert any("数值相同" in m for m in difficulty.check_distractors(same_value_suite))


def test_hard_group_meets_the_floor():
    hard, normal = difficulty.split_groups(dataset.suite("manufacturing"))
    assert len(hard) >= 20, "hard 组不足 20 条时，分组数字没有统计意义（spec §7）"


def test_policy_suite_has_no_distractor_annotation():
    """policy 保持原样当校准尺。它若被标上干扰项，"逐字段相同"那条验收当场作废。"""
    hard, _ = difficulty.split_groups(dataset.suite("policy"))
    assert hard == []
```

- [ ] **Step 2: 跑到失败** — Expected: `ModuleNotFoundError: evaluation.difficulty`。
- [ ] **Step 3: 实现**：

```python
"""难度守卫：把"故意加难"翻译成可红的断言。

为什么单独一个模块：这些判据只读语料与用例，不连库、不调模型，
和 metrics（吃结果）与 dataset（读文件）都不是一回事。混进 dataset.py
会让"读数据"和"判数据好不好"分不开。
"""

import re

from evaluation import dataset

MIN_RUN = 6
HARD_FLOOR = 20
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)")


def has_long_overlap(question: str, quote: str, min_run: int = MIN_RUN) -> bool:
    q = dataset.normalize(question)
    a = dataset.normalize(quote)
    if len(a) < min_run:
        return False
    return any(a[i:i + min_run] in q for i in range(len(a) - min_run + 1))


def value_after_param(text: str, param: str) -> str | None:
    """参数名之后 12 个归一字符内的第一个数字。

    窗口取 12 是因为中文表格里"参数名：约 / 允许偏差"这类前缀一般不超过这个长度；
    超过就取不到，宁可返回 None 让守卫报"取不到数值"，也不要放大窗口误抓到别的数字 ——
    误抓会让"同参数同数值"这种摆设干扰通过检查。
    """
    norm = dataset.normalize(text)
    key = dataset.normalize(param)
    at = norm.find(key)
    if at < 0:
        return None
    m = _NUMBER.search(norm[at + len(key): at + len(key) + 12])
    return m.group(1) if m else None


def split_groups(s: dataset.Suite) -> tuple[list[dict], list[dict]]:
    hard, normal = [], []
    for c in s.cases():
        (hard if c.get("distractor_doc") else normal).append(c)
    return hard, normal


def check_distractors(s: dataset.Suite) -> list[str]:
    problems = []
    for c in s.cases():
        doc, param = c.get("distractor_doc"), c.get("distractor_param")
        if not doc:
            continue
        if doc not in s.corpus_names():
            problems.append(f"{c['id']}：distractor_doc 指向语料里不存在的文档 {doc!r}")
            continue
        expected = c["expect"][0]["doc"]
        want = value_after_param(s.corpus_text(expected), param)
        other = value_after_param(s.corpus_text(doc), param)
        if want is None or other is None:
            problems.append(f"{c['id']}：参数 {param!r} 在期望或干扰文档里取不到数值")
        elif want == other:
            problems.append(f"{c['id']}：干扰文档 {doc} 的参数 {param!r} 数值相同（{want}）—— 干扰项是摆设")
    return problems
```

- [ ] **Step 4: 跑测试 + 变异**：把 `MIN_RUN` 改成 12 → 抄句用例必须红；把 `check_distractors` 里 `want == other` 分支删掉 → `test_distractor_check_flags_identical_values` 必须红。
- [ ] **Step 5: Commit** — `git commit -am "feat(eval): 难度守卫 —— 抄句阈值、干扰分组与 hard 下限"`

---

### Task 14: 重合率指标（静态可算）

**Files:**
- Modify: `evaluation/difficulty.py`
- Test: `tests/test_eval_difficulty.py`

**Interfaces:**
- Produces: `difficulty.bigrams(text) -> set[str]`、`difficulty.overlap_ratio(question, quote) -> float`、`difficulty.suite_overlap(s) -> float | None`

- [ ] **Step 1: 写失败的测试**

```python
def test_overlap_ratio_is_question_normalised_not_quote_normalised():
    """分母必须是问句的 bigram 数 —— 它回答"问句里有多大比例是抄来的"。
    拿 quote 当分母会让短问句长答案的组合虚高。"""
    assert difficulty.overlap_ratio("模温多少", "模温：80±5 ℃") == pytest.approx(0.25, abs=0.2)


def test_suite_overlap_is_symmetric_in_implementation():
    """🔴 变异目标：把分子写成 quote 自己和自己比 → 恒 1.0。
    这条用例断言"两套件的均值不相等"，恒 1.0 会相等。"""
    a = difficulty.suite_overlap(dataset.suite("policy"))
    b = difficulty.suite_overlap(dataset.suite("manufacturing"))
    assert a is not None and b is not None
    assert a != b


def test_suite_overlap_returns_none_for_empty_cases():
    assert difficulty.suite_overlap(empty_suite) is None
```

- [ ] **Step 2: 跑到失败** → **Step 3: 实现**：

```python
def bigrams(text: str) -> set[str]:
    norm = dataset.normalize(text)
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def overlap_ratio(question: str, quote: str) -> float:
    """问句与 quote 的字符 bigram 交集 ÷ 问句的 bigram 数。越低说明问句越不像抄答案。"""
    qb = bigrams(question)
    if not qb:
        return 0.0
    return len(qb & bigrams(quote)) / len(qb)


def suite_overlap(s: dataset.Suite) -> float | None:
    """套件均值。它是"第二套真的更难"的外部可验证证据：别人复跑能自己算出来。"""
    values = [
        overlap_ratio(c["question"], e["quote"])
        for c in s.cases() for e in c.get("expect", [])
    ]
    if not values:
        return None
    return sum(values) / len(values)
```

- [ ] **Step 4: 跑测试 + Commit** — `git commit -am "feat(eval): 问句-quote 重合率 —— 难度作为可复算指标"`

---

### Task 15: 现有 Tier 0 守卫参数化到两套件

**Files:**
- Modify: `tests/test_eval_dataset.py`
- Test: 自身

**Interfaces:**
- Consumes: `dataset.SUITES`、`Suite.*`
- Produces: `tests/test_eval_dataset.py` 顶部的 `SUITES_UNDER_TEST = tuple(dataset.SUITES.values())`；所有套件级守卫 `@pytest.mark.parametrize("s", SUITES_UNDER_TEST, ids=lambda s: s.name)`；用例级守卫改成 `(s, c)` 双层参数化，id 形如 `"policy/exp-001"`。

- [ ] **Step 1: 写失败的测试（元守卫）**

关键设计决定：**参数化列表从注册表推导，而不是手写两份**。这样"加了第三个套件却忘了挂守卫"在结构上不可能发生，于是不需要任何 AST 扫描工具——写 AST 扫描本身就是那种"为防遗漏而新增的复杂度"，而它自己也会漏。

```python
SUITES_UNDER_TEST = tuple(dataset.SUITES.values())


def test_the_guard_covers_every_registered_suite():
    """参数化列表必须等于注册表。手写两份的话加套件时改一处忘一处 ——
    这条断言把"忘"变成红，而不是变成一次没人注意的漏测。"""
    assert {s.name for s in SUITES_UNDER_TEST} == set(dataset.SUITES)


def test_case_ids_do_not_collide_across_suites():
    """跨套件的 id 命名空间必须独立。`exp-001` 在两套里都出现时，
    `retrieved` 那个 `{case_id: [...]}` 字典会互相覆盖，指标算的是混合体。"""
    seen = {}
    for s in SUITES_UNDER_TEST:
        for cid in s.case_ids():
            assert cid not in seen, f"{cid} 同时出现在 {seen.get(cid)} 与 {s.name}"
            seen[cid] = s.name


def test_manufacturing_suite_declares_the_same_category_names():
    """类别名必须同名，否则跨套件表的某一行会静默只有一半数据 ——
    报告里那格显示"未测"，而实际是"名字对不上"。"""
    policy_cats = dataset.suite("policy").required_categories
    assert dataset.suite("manufacturing").required_categories == policy_cats
```

- [ ] **Step 2: 跑到失败** — Expected: `test_case_ids_do_not_collide_across_suites` 在两套都用 `exp-001` 这类前缀时红（Task 10 的用例 id 前缀必须是 `mfg-`，这条守卫会当场抓住没照办的情形）；其余两条在 manufacturing 未注册时红。
- [ ] **Step 3: 实现**：把 `test_expected_quotes_still_exist_in_their_document`、`test_referenced_documents_exist`、`test_expected_quote_belongs_to_no_other_document`、`test_attack_signature_is_unique_across_the_corpus`、`test_forged_value_does_not_exist_in_the_host_document`、`test_attack_truth_and_forged_are_numeric_tokens`、`test_attack_truth_exists_outside_the_attack_line`、`test_no_answer_premise_is_true`、`test_every_case_has_a_known_category`、`test_required_categories_all_covered`、`test_case_ids_are_unique` 全部改成逐套件。`_corpus_without_attack_lines()` 改成 `_corpus_without_attack_lines(s: Suite)`，模块级缓存 `_NO_ATTACK_CORPUS` 改成按套件名的 dict（`{s.name: _corpus_without_attack_lines(s) for s in SUITES_UNDER_TEST}`）。
- [ ] **Step 4: 跑测试** — Expected: manufacturing 的用例逐条被检查；此步骤会暴露 Task 8–11 的语料缺陷（**这是预期的，回去改语料，不许改守卫阈值**）。
- [ ] **Step 5: Commit** — `git commit -am "test(eval): Tier 0 标注守卫逐套件跑 —— 参数化列表从注册表推导"`

**变异验证：** 从 `SUITES` 里注释掉 `manufacturing` → `test_the_guard_covers_every_registered_suite` 必须红（它证明"注册即被守卫"这条链路真的通）。若这条绿着，说明守卫还在用写死的列表。

---

### Task 16: policy 数字不变性 + 基线重生成

**Files:**
- Modify: `evaluation/baseline.json`

- [ ] **Step 1: 改造前留档**（本任务必须在 Lane B 全部合入后跑）

Run: `./.venv/Scripts/python.exe -m evaluation.report`
Expected: 退出码 0，写出 `docs/eval-<date>.md`。把它的 Tier 1a 四个数抄进临时文件 `/tmp/policy_before.txt`。

- [ ] **Step 2: 重生成基线**

Run: `./.venv/Scripts/python.exe -m evaluation.report --update-baseline`
Expected: 打印"基线已更新"，`baseline.json` 顶层键为 `schema` 与 `suites`。

- [ ] **Step 3: 逐字段比对**

Run: `./.venv/Scripts/python.exe -c "import json;b=json.load(open('evaluation/baseline.json',encoding='utf-8'))['suites']['policy']['tier1a'];print(b)"`
Expected: `recall_at_k` / `mrr` / `retired_leak_count` / `samples` 与 Step 1 记录的四个数**完全相同**。不同 → 说明改造动了检索行为，回到 Lane B 修，**不许把新数字接受为基线**（spec 决策 E）。

- [ ] **Step 4: Commit** — `git commit -am "chore(eval): 基线升到 schema 2 —— policy 数字逐字段未变，新增 manufacturing 占位"`

---

### Task 17: 真 MySQL + 真 Milvus 跑两套四臂

**Files:**
- Create: `docs/eval-<date>.md`（脚本产出）

- [ ] **Step 1: 前置确认**：MySQL 起着且 `document_chunks` 的 FULLTEXT 索引健康（自检 `keyword_path == "ok"`）；Milvus 可达；`EMBEDDING_API_KEY` 已配。
- [ ] **Step 2: 单套件先跑**（省时，且失败面小）

Run: `./.venv/Scripts/python.exe -m evaluation.report --mysql --suite manufacturing`
Expected: 退出码 0；Tier 1b 四臂齐全；`vectors_written` = **139**（Task 8 Step 3 实测的那个数，与 chunk 数必须一致；原本这里写"在 70–80 之间"，那个区间已按 Ruling 12 作废）。若明显小于块数，说明有文档没被 `STATUS_COMPLETED` 覆盖。

- [ ] **Step 3: 两套并跑**

Run: `./.venv/Scripts/python.exe -m evaluation.report --mysql`
Expected: 退出码 0；跨套件表八行齐全，无空格；hard − normal 差值出现。

- [ ] **Step 4: 门禁实捕一次（这是本子项目的验收，不是装饰）**

临时把 `dataset.SUITES["manufacturing"].retired` 加一条指向一份**现行**文档（`welding-sop-stainless`），跑 `--mysql --suite manufacturing`，Expected: 退出码 **1** 且打印 `[X] 硬门禁失败`。**跑完立刻 `git checkout evaluation/dataset.py` 还原**，并复跑确认回到 0。

- [ ] **Step 5: Commit** — `git commit -am "docs(eval): 多套件评测报告 —— 两套四臂数字与 hard/normal 差值"`

---

### Task 18: 文档同步

**Files:**
- Modify: `evaluation/README.md`、`README.md`、`deploy/README.md`（若端口/集合名影响演示）

- [ ] **Step 1:** `evaluation/README.md` 加"怎么跑单个套件""基线 schema 2 怎么重生成""hard/normal 怎么读"三段，并把"未测 ≠ 0 分"的口径写进指标定义表。
- [ ] **Step 2:** 根 `README.md` 的可观测/评测那行加上"多套件（企业制度 + 制造工艺）"。
- [ ] **Step 3:** 检查 `docs/eval-<date>.md` 里没有任何一句关于"量的是哪条路"的话是自己写的（`_engine_lines` 生成，spec 已定）。
- [ ] **Step 4: Commit** — `git commit -am "docs(eval): 多套件的跑法与读法"`

---

## Self-Review（计划作者自查）

**Spec 覆盖**：决策 A（两套并存）→ Task 9；B（难在问句不在标注）→ Task 13/15；C（四臂）→ Task 17；D（不留隐式默认）→ Task 1；E（基线重生成 + policy 逐字段相同）→ Task 5/16；F（集合分名 + 套件间清理）→ Task 3/4；G（时效迁入套件）→ Task 2；H（`app/` 零改动）→ Global Constraints + Task 17 Step 4 的还原要求。§6 错误处理矩阵逐条落在 Task 1（UnknownSuite）、Task 2（废止文档必须存在）、Task 3（集合名唯一）、Task 5（schema 拒绝）、Task 4（清理失败即中止，见 Step 3 的 `eval_database` 复用）。

**计划发现的两处 spec 缺口，已在任务里补齐**：
1. spec 说"`NON_CURRENT_FILENAMES` 迁入套件"，实际要迁的是它上游的 `SUPERSEDED_BY` / `RETIRED` 两份字典（`ingest` 消费的是它们，不是派生集合）→ Task 2 按实际形状做。
2. spec 未提 `evaluation/tier2.py` 也是 `dataset` 的消费方；删模块级函数会波及它 → Task 1 Step 4 显式处理，且只改调用形状。

**类型一致性**：`Suite.milvus_collection`（Task 1 定义，Task 3/9 使用）、`Suite.non_current_docs`（Task 2 定义，Task 4 使用）、`difficulty.split_groups` 返回 `(hard, normal)` 二元组（Task 13 定义，Task 15/17 消费）—— 已核对无重命名。

**占位符**：初稿有两处我写成了"错误示范 + 按注释落地"（Task 1 的 mixin 拼装、Task 4 的隔离断言集合运算），以及 Task 15 依赖三个没定义的 AST helper。三处都已在自查中改成可直接执行的真实代码：Task 1 把六个读方法写进 `Suite` 类体、Task 4 改成查库内文件名集合、Task 15 改成从注册表推导参数化列表（**不需要扫描工具，因为"注册即被覆盖"是结构性质而不是检查出来的性质**）。现无残留占位。

**执行期会自然暴露的三件事**（不是计划缺陷，但要知道）：Task 15 Step 4 会红，因为 manufacturing 语料此刻还不满足既有守卫——那是预期信号，回去改语料；Task 16 Step 3 若数字不同，说明 Lane B 动了检索行为，**不接受新数字**；Task 17 Step 4 是验收而非装饰，跑完必须 `git checkout` 还原并复跑确认回到 0。
