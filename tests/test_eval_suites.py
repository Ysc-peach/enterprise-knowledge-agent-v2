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
"""
import pytest

from app.config import settings
from evaluation import dataset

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
