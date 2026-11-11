"""套件注册表本身的有效性守卫（不连库、不调模型、不要 key）。

为什么单开一个文件：注册表是"新套件会不会被静默跳过"的唯一落点。
它一旦能被默认参数绕过，后面所有逐套件的守卫就都只是 policy 的守卫。

本文件五段：

1. 注册表形状：有条目、键与 `Suite.name` 同名、报错列出可用套件、`suite()` 返回顶部
   还是同一个对象（`eq=False` 之后只有身份相等可用）。
2. 转发壳契约：`_MODULE_LEVEL_READ_FUNCTIONS` 那六条模块级读函数必须全部不存在，
   而且这份清单与 `Suite` 类体里的读方法一一对应 —— 清单自己不完整时会红。
3. 时效设定：`Suite.non_current_docs` 就是泄漏门禁的材料，四条守卫分别钉住
   它的**形状**（带 `.md`，否则与结果里的 `document_name` 对不上、计数恒为 0）、
   **来源**（= superseded_by ∪ retired，不是第四份手写清单）、**非空转**
   （每个名字都得真的在语料里，spec §6），以及读取方签名里**不许有套件默认值**
   （迁移做完不能退回 `run_tier1a(k=5)` 那种隐式默认）。
4. Milvus 集合名：Task 3 之后 `Suite.milvus_collection` 有了生产读者
   （`harness` 的清空、灌向量、Tier 1b 读路径都吃它），老副本 `harness.EVAL_COLLECTION`
   已随读取方迁移一起删掉。两条守卫**遍历注册表**而不是点名某个套件：
   集合名互不相同（两套件共用一个集合 = 上一套件的向量变成这一套件的孤儿，
   占 top_k 名额）、没有条目指向生产集合 —— 加套件时最容易忘的就是这两条。
5. 漂移守卫 1 条（临时，到期即删）：还剩一个字段**在别处有老副本、而读取的那一头
   还是老副本**（类别下限走 `test_eval_dataset.REQUIRED_CATEGORIES`，
   `Suite.required_categories` 目前零读者）。在 Task 15 把读取方换成注册表之前，
   往注册表这一侧改这个字段不会改变任何行为、也不会让任何测试变红。这条把窗口期
   堵住：两处内容一漂移就红。**到期任务**写在它自己的 docstring 里，
   到期那天把那条函数删掉而不是改它 —— 没写到期日的临时守卫是会活过自己使命的。
   `milvus_collection` 那条**已在 Task 3 连同老副本 `harness.EVAL_COLLECTION` 一起
   删掉**（接替它的是上面第 4 段），`superseded_by` / `retired` 那两条**已在 Task 2
   连同老副本一起删掉**：读取方改吃注册表之后，比较对象 `harness.SUPERSEDED_BY` /
   `RETIRED` / `EVAL_COLLECTION` 不存在了，留着只会报 AttributeError，
   看起来像测试坏了而不是迁移做完了。
   只剩一份之后，守卫比的不再是"两份像不像"，而是"这一份对不对"。
6. 缓存键的目录那一维：两个套件、两个目录、同一个文件名，各自读到自己那份正文。
7. 基线 schema 2（Task 5）：v1 结构被拒绝而不是被静默迁移；`slim_results` 的形状；
   差异文案带套件前缀；`None` 档不参与退步判定；写出去读回来必须等值。
   夹具 `sample_results_two_suites` / `sample_baseline` 在 `tests/conftest.py`，
   Task 6/7 的用例吃的是同一份形状。
8. 逐套件门禁与 `--suite`（Task 6）：见本文件末尾那一节。
"""
import json

import pytest

from app.config import settings
from evaluation import dataset, report

# 转发壳契约的**完整**清单，不是示例：六条正好是 `Suite` 类体里那六个读方法。
# 少查任意一条，就等于给
# `def normalized_corpus(name): return suite("policy").normalized_corpus(name)`
# 这种壳留了门 —— 它不会让现有调用报错，只会让"隐式默认套件"重新变成合法调用，
# 而这正是本任务要关掉的那个失败模式。
# 下面 test_forwarding_shell_list_is_exhaustive 负责在清单本身过期时先红。
_MODULE_LEVEL_READ_FUNCTIONS = (
    "cases",
    "case_ids",
    "corpus_files",
    "corpus_names",
    "corpus_text",
    "normalized_corpus",
)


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
    清单见 `_MODULE_LEVEL_READ_FUNCTIONS`：六个读方法一个都不能留模块级壳。
    """
    for func_name in _MODULE_LEVEL_READ_FUNCTIONS:
        assert not hasattr(dataset, func_name), (
            f"模块级 {func_name}() 必须删掉，改成 Suite.{func_name}() —— "
            "转发壳会恢复隐式默认套件（spec 决策 D）"
        )


def test_forwarding_shell_list_is_exhaustive():
    """清单必须等于 `Suite` 的读方法集合，否则"六条全部覆盖"这句话本身会过期。

    防的是这个：后面某个任务给 `Suite` 加了第七个读方法却没人往清单里加，
    于是清单从"契约的全部"悄悄退化成"契约的示例" —— 而只有这条守卫说得出区别。
    """
    defined = {
        n
        for n, v in vars(dataset.Suite).items()
        if callable(v)
        and not n.startswith("_")
        and n not in dataset.Suite.__dataclass_fields__
    }
    assert defined == set(_MODULE_LEVEL_READ_FUNCTIONS), (
        f"Suite 的读方法 {sorted(defined)} 与转发壳清单 "
        f"{sorted(_MODULE_LEVEL_READ_FUNCTIONS)} 不再一一对应 —— "
        "加了读方法就要同时决定它禁不禁模块级壳，并把名字写进清单"
    )


def test_suite_returns_the_registry_singleton():
    """`suite()` 必须返回注册表里**那同一个对象**。

    `eq=False` 让 Suite 的相等退化成身份相等，而后面逐套件的任务（Task 4/6/15）
    就是拿"传进来的套件 == 注册表里那个"来判的；工厂要是返回副本
    （`dataclasses.replace(...)`、每次重建），这些比较会静默变假。
    """
    assert dataset.suite("policy") is dataset.SUITES["policy"]


def test_suite_is_hashable_despite_dict_fields():
    """Suite 带 dict 字段（时效设定），frozen dataclass 默认会生成按字段取哈希的
    __hash__ —— 真去哈希就会 TypeError。eq=False 让它退回身份哈希，
    而注册表本来就是单例，按值相等在这里没有意义。
    """
    assert hash(dataset.suite("policy")) is not None


# ==================== 时效设定：注册表是唯一来源 ====================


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


def test_the_suite_parameter_never_gets_a_default():
    """长期守卫：`s` 这个参数**不许有默认值** —— 迁移完成后更不能让人退回隐式默认。

    计划里"不给签名加默认值"这条一旦被破，`harness.run_tier1a(k=5)` 就重新变成合法调用，
    而它默认吃 policy：新套件注册进来后 CI 照样全绿，却一条它的用例都没跑过 ——
    这正是本计划要防的那类最难发现的错，所以它不能只活在注释里。
    只查 `s`：`backend` 有默认值是另一回事，它决定"这台机器连哪个库"，不决定"量哪套语料"。

    ⚠️ **清单要跟着签名走**：任何函数把套件参数加进签名，就要同时进这个循环 ——
    `run_tier1b` 在 Task 4 换成了 `(s, k, backend)`，漏掉它的话那句"全部覆盖"就是空话。
    """
    import inspect

    from evaluation import harness

    for fn in (
        harness.ingest,
        harness.eval_database,
        harness.run_tier1a,
        harness.run_tier1b,
    ):
        param = inspect.signature(fn).parameters.get("s")
        assert param is not None, f"{fn.__name__} 不再收套件参数了 —— 读取方又要自己找语料"
        assert param.default is inspect.Parameter.empty, (
            f"{fn.__name__} 的套件参数带了默认值 {param.default!r}："
            "隐式默认套件回来了（spec 决策 D），新套件会被静默跳过"
        )


def test_the_collection_parameter_never_gets_a_default():
    """🔴 同上一条的**集合名那一维**：`collection` 参数不许有默认值。

    为什么单开一条而不是并进上面那条：`harness._eval_collection` 的 docstring 写着
    "参数不许有默认值，更不许在这里回落到 `settings.MILVUS_COLLECTION`"，而在那句话
    写下时**没有任何用例能让它变红** —— 不能失败的规则是约定，不是标准。
    Task 2 的变异已经演示过参数重新拿到默认值时约 50 条用例照样绿。

    默认值在这里不是风格问题：`collection="document_chunks_eval"` 会让"忘了传参数"
    成为一次合法调用，而忘了传的那一层是 Milvus 的**写入与清空** —— 两个套件共用一个
    集合时上一套件的向量变成这一套件的孤儿（`reset_eval_collection` 的 docstring 记着
    2026-10-19 那次事故），而回落成配置里的生产集合更是直接清掉别人的向量。
    """
    import inspect

    from evaluation import harness

    for fn in (
        harness._eval_collection,
        harness.reset_eval_collection,
        harness.embed_corpus,
    ):
        param = inspect.signature(fn).parameters.get("collection")
        assert param is not None, (
            f"{fn.__name__} 不再收集合名参数了 —— 名字又要从配置或常量里自己找"
        )
        assert param.default is inspect.Parameter.empty, (
            f"{fn.__name__} 的集合名参数带了默认值 {param.default!r}："
            "漏传参数不再报错，评测会写进另一个套件（或生产）的集合"
        )


# ==================== Milvus 集合名：注册表是唯一来源 ====================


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


# ==================== 漂移守卫（临时，到期即删） ====================


def test_required_categories_still_matches_tier0_guard():
    """⏳ 临时守卫 —— **Task 15** 把 Tier 0 守卫逐套件化后删掉本函数。

    Tier 0 现在吃的是 `tests/test_eval_dataset.py` 里那份 `REQUIRED_CATEGORIES`，
    `Suite.required_categories` 目前**零读者**。往注册表加一个类别不会让任何守卫
    要求它，反之亦然 —— 于是"注册表里有、守卫不读"的假字段可以长期存在。

    这份常量来自第二次导入（`tests.test_eval_dataset` 与 pytest 收集的
    `test_eval_dataset` 是两个模块对象）：比的是常量的值，不是模块身份，无所谓。
    """
    from tests import test_eval_dataset

    assert dataset.suite("policy").required_categories == frozenset(
        test_eval_dataset.REQUIRED_CATEGORIES
    ), (
        "注册表的 required_categories 与 test_eval_dataset.REQUIRED_CATEGORIES 漂移了："
        "Task 15 之前两处必须一起改，Task 15 之后删掉本守卫"
    )


# ==================== 缓存键的目录那一维 ====================


def test_corpus_cache_is_keyed_by_directory_not_only_by_document_name(tmp_path):
    """两个套件、两个目录、**同一个文件名**、不同正文 —— 各自读到各自的正文。

    这是唯一能证明缓存键里目录那一维承重的证据。`_corpus_text_cached` /
    `_normalized_corpus_cached` 的键是 (目录字符串, 文档名)，只按文档名下键的话
    不会让任何现有测试变红（policy 只有一份语料），而 Task 9 注册 corpus_mfg 时
    两份语料几乎必然重名（都是 `xxx-2024.md` 这种），症状是"制造业的召回按 policy
    的正文判定" —— 错数字，没有红。

    套件按 Ruling 2 现场构造，**不进注册表**：往 SUITES 里塞测试套件会污染所有
    遍历注册表的守卫。
    """

    def make(tag: str, body: str) -> dataset.Suite:
        corpus_dir = tmp_path / tag
        corpus_dir.mkdir()
        (corpus_dir / "shared-name.md").write_text(body, encoding="utf-8")
        return dataset.Suite(
            name=tag,
            corpus_dir=corpus_dir,
            cases_file=corpus_dir / "cases.jsonl",
            milvus_collection=f"collection_{tag}",
            superseded_by={},
            retired={},
            required_categories=frozenset(),
        )

    a = make("suite_a", "差旅报销上限 500 元")
    b = make("suite_b", "差旅报销上限 800 元")

    # 先读 a 再读 b：只按文档名下键时，b 会命中 a 缓存下来的那份正文。
    assert a.corpus_text("shared-name") == "差旅报销上限 500 元"
    assert b.corpus_text("shared-name") == "差旅报销上限 800 元"
    assert a.normalized_corpus("shared-name") == dataset.normalize("差旅报销上限 500 元")
    assert b.normalized_corpus("shared-name") == dataset.normalize("差旅报销上限 800 元")


# ==================== 基线 schema 2：套件维度 ====================
#
# 这一节测的是"基线怎么读、怎么写、怎么比"，不测数字。
# 为什么 schema 必须写在文件里并由读的一方**判**：基线是一个可 diff 的文件，
# 而 diff 不出结构。扁平的 v1 与按套件分层的 v2 都能被 `json.loads` 读成 dict，
# 静默迁移的结果是每一档都比对不到基线（键形状对不上），报告看起来像"第一次跑"，
# 而退步门禁在那一刻已经悄悄不再生效。spec 决策 E 选的是另一种做法：
# **拒绝 + 给出一条能照做的命令**，让人重生成一次基线，让旧数字的去留成为一个
# 被人看见的决定，而不是代码里的一次自动兼容。


def test_v1_baseline_is_rejected_not_migrated(tmp_path):
    """静默迁移会让"旧基线"继续参与退步判定，而它的键形状已经对不上 ——
    结果是所有档都比对不到基线，报告看起来像"第一次跑"。"""
    p = tmp_path / "baseline.json"
    p.write_text(json.dumps({"tier1a": {"recall_at_k": 1.0}}), encoding="utf-8")
    with pytest.raises(report.BaselineSchemaMismatch) as exc:
        report.load_baseline(p)
    assert "--update-baseline" in str(exc.value)


def test_missing_baseline_is_none_not_an_error(tmp_path):
    """第一次跑没有基线文件，这不是错误：报告要说"本次结果将成为基线"。
    把它和 schema 不符混成一种失败，新克隆的人第一次跑就会被一句"结构不对"吓住。"""
    assert report.load_baseline(tmp_path / "does-not-exist.json") is None


def test_slim_results_shape(sample_results_two_suites):
    out = report.slim_results(sample_results_two_suites())
    assert out["schema"] == 2
    assert set(out["suites"]) == {"policy", "manufacturing"}
    assert set(out["suites"]["policy"]) == {"tier1a", "tier1b", "tier2"}


def test_slim_results_drops_the_narrative_keys(sample_results_two_suites):
    """`tier1b_skipped` 是一句**说明**，不是指标。混进基线后它就变成了一个字符串，
    下一次比较读 `base["recall_at_k"]` 会当场 TypeError —— 而崩在写基线那一步
    等于把基线清空（这个坑在扁平时代就踩过一次）。"""
    out = report.slim_results(sample_results_two_suites())
    assert "tier1b_skipped" not in out["suites"]["policy"]
    assert "backend" not in out
    assert "requested_suites" not in out


def test_compare_prefixes_the_suite_name(sample_results_two_suites, sample_baseline):
    """不带套件名的退步文案在多套件下无法定位 —— "tier1a.recall@1 退步"
    是哪一个套件的？没人知道。"""
    problems = report.compare_with_baseline(
        report.slim_results(sample_results_two_suites(recall=0.80)),
        sample_baseline(recall=0.90),
    )
    assert any(p.startswith("policy.tier1a.") for p in problems)
    assert any(p.startswith("manufacturing.tier1a.") for p in problems)


def test_none_tier_never_counts_as_regression(sample_results_two_suites, sample_baseline):
    """未测 ≠ 测了但全错。沿用现有 None 口径，只是多套一层。"""
    problems = report.compare_with_baseline(
        report.slim_results(sample_results_two_suites(tier1b=None)), sample_baseline(),
    )
    assert not any("tier1b" in p for p in problems)


def test_default_sample_results_are_not_a_regression(sample_results_two_suites, sample_baseline):
    """夹具的默认值必须能"默认对默认比不出问题"。
    这条是给上面两条用例的地基：如果两份夹具的数字漂了，"没退步"这句话就再也
    不构成证据 —— 而它正是门禁 0 号退出码的那个形状。"""
    assert report.compare_with_baseline(
        report.slim_results(sample_results_two_suites()), sample_baseline()
    ) == []


def test_metrics_evaluate_emits_no_recall_at_1():
    """🔴 生产者事实：`metrics.evaluate` **不发** `recall_at_1` 这个键。

    为什么要把一句"不存在"写成用例：Task 5 的退步循环里那句
    `for key in (…, "recall_at_1", …)` 能不能工作，全看比较的两侧拿没拿到这个键。
    生产侧只有 `recall_by_k`（`harness.run_tier1b` 逐 k 调 `evaluate` 之后挂上去的），
    `recall_at_1` 是 `slim_results` 从 `recall_by_k["1"]` **造**出来的。
    这个事实一旦反过来（哪天 metrics 自己发 @1 了），本条会红，
    而它红的时候正是"比较两侧形状要重新对齐"的时候 —— 那才是它守的东西。
    """
    from evaluation import metrics

    assert "recall_at_1" not in metrics.evaluate([], {}, k=5)


def test_recall_at_1_only_reaches_the_baseline_through_slim_results(
    sample_results_two_suites
):
    """`recall_at_1` 的**唯一**生产者就是 `slim_results`，值来自 `recall_by_k["1"]`。

    这条把上面那条事实和它下面的取数路径接起来：如果 slim 不做了这件事，
    退步循环里那个键就两侧都是 None，整个 @1 维度当场失效（而没人会红 ——
    除非有人像下面 `test_main_catches_a_rerank_recall_at_1_regression` 那样
    从 CLI 那头打一遍）。
    """
    results = sample_results_two_suites()
    slim = report.slim_results(results)
    arm = results["suites"]["policy"]["tier1b"]["arms"]["hybrid+rerank"]
    assert slim["suites"]["policy"]["tier1b"]["recall_at_1"] == arm["recall_by_k"]["1"]
    # 未瘦身的形状里**没有**这个键 —— 这正是"拿 results 去比"会死掉的原因
    assert "recall_at_1" not in results["suites"]["policy"]["tier1b"]


def test_main_catches_a_rerank_recall_at_1_regression(
    monkeypatch, tmp_path, sample_results_two_suites, sample_baseline, capsys
):
    """🔴 "重排把第一名弄丢了"必须让 CLI 退到 2 —— 而不是零信号。

    为什么形状要改 `recall_by_k` 而不是改某个顶层数：`hybrid+rerank` 臂的 @1 是
    `recall_by_k["1"]`，`recall@5` 与 MRR 都不动。也就是说**只有** @1 这一维有鉴别力
    （`harness.py` 在 `recall_by_k` 上方那段注释写的就是这件事），
    一旦比较读的是没被 slim 过的结果，这个维度就是死的，而整条退步门禁看上去仍然在工作。
    实测：改之前 `main` 传的是未 slim 的 `results`，本条 rc=0、差异清单为空。
    """
    results = sample_results_two_suites()
    for tiers in results["suites"].values():
        tiers["tier1b"]["arms"]["hybrid+rerank"]["recall_by_k"]["1"] = 0.55

    stub_main_run(monkeypatch, tmp_path, results, sample_baseline())
    assert report.main(["--tier1b"]) == 2, capsys.readouterr().out
    printed = capsys.readouterr().out
    assert "policy.tier1b.recall_at_1 退步" in printed, printed


def test_a_suite_missing_from_the_baseline_is_named_not_silently_ignored(
    sample_results_two_suites, sample_baseline
):
    """新套件第一次跑没有基线可比，这必须**说出来**。
    静默跳过 = "报告里没有这一行"，而读者会把它当成"这一套没问题"。"""
    baseline = sample_baseline()
    del baseline["suites"]["manufacturing"]
    problems = report.compare_with_baseline(
        report.slim_results(sample_results_two_suites()), baseline
    )
    assert any("manufacturing" in p for p in problems)
    # 而它不能同时被算成退步：没有基线就没有"退步"这个判断的根据
    assert not any("退步" in p for p in problems)


def test_baseline_round_trips_through_the_file(sample_results_two_suites, tmp_path):
    """写出去再读回来必须是同一份东西。
    只测其中一半的话，`slim_results` 与 `load_baseline` 对"什么算合法基线"
    可以各写一套，而这两处不一致只有在真跑一次 --update-baseline 时才暴露。"""
    slim = report.slim_results(sample_results_two_suites())
    p = tmp_path / "baseline.json"
    p.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
    assert report.load_baseline(p) == slim


def test_the_baseline_fixture_is_the_shape_the_producer_writes(
    sample_results_two_suites, sample_baseline
):
    """`sample_baseline()` 必须逐字等于 `slim_results(同形状结果)`。

    为什么单独一条：`evaluation/baseline.json` 是 `slim_results` 写的，
    而退步用例吃的是夹具写的。两份各写各的，"比不出退步"量的就只是夹具自己的
    一致性 —— 夹具多写一个键、少写一个键，比较两侧都会跟着错，而且错得很好看。
    """
    assert report.slim_results(sample_results_two_suites())["suites"] == \
        sample_baseline()["suites"]


# ==================== 逐套件门禁与 --suite（Task 6） ====================#
# 门禁段被抽成 `report.evaluate_gate(results, problems)`，这里的用例**直接调它**：
# 跑 `main()` 会写 docs/、写 evaluation/results/、还可能打网络，
# 而这三件事都与"退出码算得对不对"无关。


def gate_exit(results: dict, baseline=None) -> int:
    """按给定的结果（和可选基线）算一次退出码。

    ⚠️ 比较的是 `slim_results(results)` 而不是 `results` —— 这不是风格选择：
    `main()` 递给 `compare_with_baseline` 的就是瘦身后的那份（生产者只在
    `recall_by_k` 里给 @1/@3/@5，`recall_at_1` 这个键由 `slim_results` 造出来）。
    这里跟着生产走同一个形状，否则本文件的门禁用例量的是一条 CLI 上不存在的路径
    —— Task 5 的退步循环就是这样在生产里死掉而 1540 条用例全绿的。
    """
    return report.evaluate_gate(
        results, report.compare_with_baseline(report.slim_results(results), baseline)
    )


def stub_main_run(monkeypatch, tmp_path, results: dict, baseline: dict | None):
    """把 `main()` 接上假结果与 tmp 路径，返回基线文件路径。

    为什么要跑 `main()` 而不只调门禁函数：`main` 是**唯一**把"结果形状"和
    "基线形状"接到一起的地方。只调 `compare_with_baseline` 的用例可以各自挑一份
    对得上的假数据，于是"CLI 上传错了对象"这一类错没有观测点 —— 实测就是这一条。
    ⚠️ 三个写盘路径全钉到 tmp：不许覆盖 docs/、results/、evaluation/baseline.json。
    """
    monkeypatch.setattr(report, "run_all", lambda **kw: results)
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")
    baseline_file = tmp_path / "baseline.json"
    if baseline is not None:
        baseline_file.write_text(
            json.dumps(baseline, ensure_ascii=False), encoding="utf-8"
        )
    monkeypatch.setattr(report, "BASELINE_FILE", baseline_file)
    return baseline_file


def test_gate_fails_when_only_the_second_suite_leaks(sample_results_two_suites):
    """🔴 本任务的全部意义在这一条。只查 suites 字典第一个键的实现
    （`next(iter(...))`）能过掉其他所有用例。"""
    results = sample_results_two_suites()
    results["suites"]["manufacturing"]["tier1a"]["retired_leak_count"] = 1
    assert gate_exit(results) == 1


def test_gate_passes_when_every_suite_leak_zero(sample_results_two_suites):
    assert gate_exit(sample_results_two_suites()) == 0


def test_gate_names_every_leaking_suite(sample_results_two_suites, capsys):
    """两套都泄漏时报错要**同时点名两套**。
    只报第一个的实现能让退出码正确、信息不全 —— 修的人据此只查一套，
    另一套还在漏，而他已经认为自己在修了。
    所以这里断的是**打印出来的那句话**，不只是退出码：码对、名字少一个是同一种故障。
    """
    results = sample_results_two_suites()
    for tiers in results["suites"].values():
        tiers["tier1a"]["retired_leak_count"] = 3

    assert gate_exit(results) == 1
    printed = capsys.readouterr().out
    assert "policy" in printed, printed
    assert "manufacturing" in printed, printed


def test_tier1b_leak_is_a_warning_not_a_build_failure(sample_results_two_suites):
    """spec §4.4：把 Tier 1b 纳入退出码 = 让"外部依赖没跑成"与"废止文档漏了"
    共用同一个红色信号，而那是本项目最反对的失败形状。"""
    results = sample_results_two_suites(tier1b_leak=2)
    assert gate_exit(results) == 0
    assert any("manufacturing.tier1b" in w for w in report.leak_warnings(results))


def test_a_tier_that_did_not_run_is_not_reported_as_clean(sample_results_two_suites):
    """Tier 1b 没跑（None）时 `leak_warnings` 必须**闭嘴**，而不是写一条"泄漏 0"。
    "0" 在这里会被读成"检查过，没问题" —— 那是把没测包装成通过。"""
    assert report.leak_warnings(sample_results_two_suites(tier1b=None)) == []


def test_gate_returns_three_when_a_suite_has_no_tier1a(sample_results_two_suites):
    """有套件该有数字却是 None → 3，别把没测当过了（沿用扁平时代的语义，只是逐套件）。

    ⚠️ 这条吃的形状 `run_all` **产不出来**（`harness.run_tier1a` 永远返回 dict），
    它是"整档缺失"的下界守卫。真正会发生的未测形状见下面两条 —— 那两条才是
    Task 9 注册第二套件那天会踩到的。
    """
    results = sample_results_two_suites()
    results["suites"]["manufacturing"]["tier1a"] = None
    assert gate_exit(results) == 3


def test_gate_returns_three_when_the_leak_count_is_not_a_number(sample_results_two_suites):
    """🔴 `retired_leak_count is None` 是**没数出来**，不是"查过、干净"。

    这个形状是真实存在的：`harness._skipped()` 就写 `retired_leak_count=None`，
    而 `metrics.ratio` 的口径是"分母为 0 → None"。改之前这里用裸真值判断
    （`if (tiers.get("tier1a") or {}).get("retired_leak_count")`）—— None 是假值，
    于是这一档以退出码 0 过关，报告里那一格写 `0`：一次没跑的泄漏检查被交付成
    "泄漏 0 条"。渲染层当年就是发现了自己这一侧有同一个洞才抽出 `_count_cell`；
    门禁那一侧的 `or 0` 同族写法一直留到今天。
    """
    results = sample_results_two_suites()
    results["suites"]["manufacturing"]["tier1a"]["retired_leak_count"] = None
    assert gate_exit(results) == 3, "None 泄漏计数不许算通过"


def test_gate_returns_three_when_a_suite_graded_no_cases(sample_results_two_suites):
    """🔴 一条用例都没判分的套件，"泄漏 0"是同义反复 —— 它什么都没挡。

    Task 9 把 manufacturing 注册进来的那天就会走到这里：语料先落地、用例集后落地，
    或者用例文件的 `expect` 全被写坏 → `graded == 0` → `recall=None`、`leaks=[]`。
    报告于是显示这一套"泄漏 0、门禁绿"，而它其实是空转。0 条判分不构成 verdict。
    """
    results = sample_results_two_suites()
    t1a = results["suites"]["manufacturing"]["tier1a"]
    t1a["samples"]["graded"] = 0
    t1a["recall_at_k"] = t1a["mrr"] = None      # metrics 的口径：分母 0 → None
    assert gate_exit(results) == 3


def test_gate_still_passes_a_real_zero_leak_count(sample_results_two_suites):
    """反面对照：真的查过（graded>0）且泄漏为 int 0，才许是 0 号退出码。

    上面三条把"未测"一路抬到 3，这条负责证明没有把它改成"0 也算未测"——
    否则硬门禁永远给不出结论，等于没有门禁。
    """
    assert gate_exit(sample_results_two_suites()) == 0


def test_gate_returns_two_on_a_regression(sample_results_two_suites, sample_baseline):
    assert gate_exit(sample_results_two_suites(recall=0.80), sample_baseline(recall=0.90)) == 2


def test_gate_treats_an_empty_suite_selection_as_no_verdict(sample_results_two_suites):
    """`{"suites": {}}` 不是"全部通过"，是"什么都没测"。
    `--suite` 过滤一旦能产出空集合，`return 0` 就等于给一次空跑发了绿牌。"""
    results = sample_results_two_suites()
    results["suites"] = {}
    results["requested_suites"] = []
    assert gate_exit(results) == 3


def test_leak_hard_gate_outranks_a_regression(sample_results_two_suites, sample_baseline):
    """两套同时"泄漏 + 退步"时报 1 不报 2：1 是"已经给了错依据"，
    2 只是"数字变差了"。CI 的作者据这句话决定先修哪个。"""
    results = sample_results_two_suites(recall=0.80)
    results["suites"]["policy"]["tier1a"]["retired_leak_count"] = 1
    assert gate_exit(results, sample_baseline(recall=0.90)) == 1


def _stub_suite(name: str) -> dataset.Suite:
    """一个够进注册表的最小套件。**只配合 `monkeypatch.setitem` 用**（teardown 还原），
    所以它不会污染那些遍历注册表的长期守卫 —— 那正是本文件
    `test_corpus_cache_is_keyed_by_directory_not_only_by_document_name` 拒绝往
    `SUITES` 里塞东西的原因：塞了不还原=污染，还原=只在本用例内可见。
    """
    return dataset.Suite(
        name=name, corpus_dir=dataset.ROOT / "corpus",
        cases_file=dataset.ROOT / "cases.jsonl",
        milvus_collection=f"document_chunks_eval_{name}",
        superseded_by={}, retired={}, required_categories=frozenset(),
    )


def test_suites_from_argv_is_repeatable_and_rejects_unknown(monkeypatch):
    """`--suite` 可重复、顺序保留、不认识就报错并列出可用的。

    第二个名字用 `monkeypatch.setitem` 临时挂进注册表：`manufacturing` 是 Task 9 的
    交付物，而**校验必须打在注册表上** —— 这正是想要的行为：拼错的名字要在这里当场
    报错（一句话就能改），而不是等 `run_all` 灌完第一套语料、进到第二套时才抛。
    所以这里的夹具不是妥协，它测的就是"注册表是唯一名单"这一条。
    """
    monkeypatch.setitem(dataset.SUITES, "manufacturing", _stub_suite("manufacturing"))
    assert report.suites_from_argv(["--suite", "policy"]) == ("policy",)
    assert report.suites_from_argv(
        ["--suite", "policy", "--suite", "manufacturing"]
    ) == ("policy", "manufacturing")
    assert report.suites_from_argv([]) is None
    with pytest.raises(report.UnknownSuite, match="policy"):
        report.suites_from_argv(["--suite", "nope"])


def test_suites_from_argv_treats_a_missing_value_as_unknown_suite():
    """`--suite` 后面没名字：报成"不认识这个套件名 + 可用列表"，
    而不是让 argparse/ValueError 的 traceback 以退出码 1 走人 ——
    1 在本工具里专指"废止文档被召回"，一次拼写错误不该冒充硬门禁失败。"""
    with pytest.raises(report.UnknownSuite, match="可用套件"):
        report.suites_from_argv(["--suite"])


def test_suites_from_argv_dedupes_repeated_names_and_keeps_the_order(monkeypatch):
    """🔴 重复的名字只留一个，且留的是**第一次**出现的位置。

    去重为什么归这一层管而不是 `run_all`：`--mysql` 下每个套件都是
    "建库 + 灌语料 + 四臂真 embedding"，`--suite policy --suite policy` 在去重之前
    是**两倍的 embedding 花费**，而 `run_all` 写的是按名字键控的 dict，
    跑两遍只留一份结果 —— 于是 `requested_suites=["policy","policy"]` 与
    `suites` 的一个键对不上，正是 `test_requested_suites_records_what_was_actually_run`
    声称守着的那个不变量（它迄今只被喂过一个名字）。
    """
    monkeypatch.setitem(dataset.SUITES, "manufacturing", _stub_suite("manufacturing"))
    assert report.suites_from_argv(["--suite", "policy", "--suite", "policy"]) == ("policy",)
    assert report.suites_from_argv(
        ["--suite", "manufacturing", "--suite", "policy", "--suite", "manufacturing"]
    ) == ("manufacturing", "policy")


def test_suites_from_argv_supports_the_equals_form(monkeypatch):
    """`--suite=policy` 必须**要么被支持、要么被响亮地拒绝**，不许被忽略。

    改之前它是被忽略的那种：`argv[i] == "--suite"` 认不出带等号的那一种写法，
    循环直接跳过，返回 `None` —— 而 `None` 的含义是"跑全部注册套件"。
    也就是说一个只想跑 policy 的人，因为写法的缘故跑了全部套件；
    在 `--mysql` 下这是成倍的 embedding 花费，而且没有任何一句话提示过。
    """
    monkeypatch.setitem(dataset.SUITES, "manufacturing", _stub_suite("manufacturing"))
    assert report.suites_from_argv(["--suite=policy"]) == ("policy",)
    assert report.suites_from_argv(
        ["--suite=policy", "--suite=manufacturing"]
    ) == ("policy", "manufacturing")


def test_the_equals_form_still_validates_and_still_rejects_an_empty_value(monkeypatch):
    """带等号的写法共用同一套校验：空值与错名字都要当场报错（并列出可用套件）。"""
    with pytest.raises(report.UnknownSuite, match="可用套件"):
        report.suites_from_argv(["--suite="])
    with pytest.raises(report.UnknownSuite, match="policy"):
        report.suites_from_argv(["--suite=nope"])


# ==================== 基线在**跑之前**读（Task 16 会当面撞上的那面墙） ====================
#
# 三条主张，都关于"唯一的补救手段写在那个手段救不了的失败之后"这一件事：
#
# 1. `--update-baseline` 是本文件对"基线结构过期"给出的**指定**出路（报错消息里
#    就是这一句命令）。而 `main` 把 `load_baseline` 放在 `run_all` 之后、
#    把 `return 3` 放在 `if update_baseline:` 那段写盘**之前** —— 于是照着报错
#    去敲的人得到的是：同一句报错、退出码 3、文件一个字节没变。
#    唯一的出路是手删 `evaluation/baseline.json`，而那正是"旧数字的去留"这个
#    本设计声明必须是**被人看见的决定**（spec 决策 E）—— 删文件不是决定，是事故。
# 2. 顺序还带来一次白烧：`--mysql` / `--tier1b` 的 embedding 花费在基线被验证**之前**
#    就付掉了，然后因为 3 号退出码什么都不写地带走。
# 3. `load_baseline` 当时只判 `schema` 一个字段。坏 JSON 与非 dict 的顶层分别以
#    `JSONDecodeError` / `AttributeError` 冒出 → 未捕获 → 进程退出码 **1**，
#    而 1 在本文件里专指"非现行文档被召回"（docstring 第 5 行）。
#    一次基线文件坏了冒充一次硬门禁失败，正是这套退出码设计反对的形状。

V1_BASELINE = '{"tier1a": {"recall_at_k": 1.0}}'
CORRUPT_BASELINES = ("{ 不是 JSON", "[1, 2, 3]", '"一个字符串"')


def test_update_baseline_regenerates_a_schema_mismatched_baseline(
    monkeypatch, tmp_path, sample_results_two_suites, capsys
):
    """🔴 报错里那句"请用 --update-baseline 重生成"必须**真的**能重生成。"""
    results = sample_results_two_suites()
    baseline_file = stub_main_run(monkeypatch, tmp_path, results, None)
    baseline_file.write_text(V1_BASELINE, encoding="utf-8")
    before = baseline_file.read_bytes()

    assert report.main(["--update-baseline"]) == 0, capsys.readouterr().out
    assert baseline_file.read_bytes() != before, "文件一个字节没动 —— 报错指的路是死路"
    assert report.load_baseline(baseline_file)["schema"] == report.BASELINE_SCHEMA
    # 旧数字作废这件事必须**留下话**，而不是静默覆盖（spec 决策 E 的"被人看见"）
    printed = capsys.readouterr().out
    assert "基线结构不是 schema" in printed, printed


@pytest.mark.parametrize("corrupt_body", CORRUPT_BASELINES)
def test_a_corrupt_or_non_dict_baseline_is_rescued_by_update_baseline_too(
    monkeypatch, tmp_path, sample_results_two_suites, corrupt_body
):
    """坏文件与非 dict 的顶层同样要能被 `--update-baseline` 救回来。

    只对 schema 不符开这个口子是不够的：那三种坏形状今天连"读"这一步都过不去，
    而以 `BaselineSchemaMismatch` 之外的异常冒出时，`main` 的 except 根本接不住。
    """
    baseline_file = stub_main_run(monkeypatch, tmp_path, sample_results_two_suites(), None)
    baseline_file.write_text(corrupt_body, encoding="utf-8")

    assert report.main(["--update-baseline"]) == 0
    assert report.load_baseline(baseline_file)["schema"] == report.BASELINE_SCHEMA


@pytest.mark.parametrize("corrupt_body", CORRUPT_BASELINES)
def test_a_corrupt_baseline_exits_3_not_1(
    monkeypatch, tmp_path, sample_results_two_suites, corrupt_body
):
    """🔴 坏基线要说"没有结论"（3），不许以未捕获异常的形式冒充硬门禁失败（1）。"""
    calls: list = []
    monkeypatch.setattr(report, "run_all",
                        lambda **kw: calls.append(kw) or sample_results_two_suites())
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(corrupt_body, encoding="utf-8")
    monkeypatch.setattr(report, "BASELINE_FILE", baseline_file)
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")

    assert report.main([]) == 3, f"{corrupt_body!r} 走漏成了别的退出码"
    assert calls == [], "基线读不成之前就开跑了"


def test_an_unusable_baseline_is_validated_before_the_expensive_run(
    monkeypatch, tmp_path, sample_results_two_suites
):
    """🔴 顺序守卫：先验证基线，再花钱。

    `run_all` 在 `--mysql` 下是"建库 + 灌语料 + 四臂真 embedding"。改之前它跑在
    `load_baseline` 前面，于是基线过期的一次运行先烧完钱、再 return 3、什么都不写 ——
    一条 `--update-baseline` 都救不了，因为写盘在那之后。
    """
    calls: list = []
    monkeypatch.setattr(report, "run_all",
                        lambda **kw: calls.append(kw) or sample_results_two_suites())
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(V1_BASELINE, encoding="utf-8")
    monkeypatch.setattr(report, "BASELINE_FILE", baseline_file)
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")

    assert report.main(["--mysql"]) == 3
    assert calls == [], "基线还没验就把钱花了"
    assert not (tmp_path / "results").exists(), "一次没有结论的运行不该留下结果文件"
    assert not (tmp_path / "docs").exists(), "同上，报告也不写"


def test_load_baseline_rejects_a_non_dict_json_without_attribute_error(tmp_path):
    """顶层是数组 / 字符串时，不许冒 `AttributeError`（`data.get` 在那里会炸）。"""
    for body in CORRUPT_BASELINES:
        p = tmp_path / "baseline.json"
        p.write_text(body, encoding="utf-8")
        with pytest.raises(report.BaselineError):
            report.load_baseline(p)


def test_schema_mismatch_is_still_its_own_typed_failure(tmp_path):
    """分开两种失败：`BaselineSchemaMismatch` 是"过期，重生成即可"，
    `BaselineUnreadable` 是"文件本身坏了，先看一眼再谈重生成"。
    混成一句"基线读不了"，人就不知道下一步是重生成还是去修文件 —— 这正是
    本文件给 `UnknownSuite` 定下的"一个信号只有一个意思"的同一套纪律。"""
    p = tmp_path / "baseline.json"
    p.write_text(V1_BASELINE, encoding="utf-8")
    with pytest.raises(report.BaselineSchemaMismatch):
        report.load_baseline(p)
    assert issubclass(report.BaselineSchemaMismatch, report.BaselineError)
    assert issubclass(report.BaselineUnreadable, report.BaselineError)
    assert report.BaselineSchemaMismatch is not report.BaselineUnreadable
