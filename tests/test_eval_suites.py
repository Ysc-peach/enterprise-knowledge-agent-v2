"""套件注册表本身的有效性守卫（不连库、不调模型、不要 key）。

为什么单开一个文件：注册表是"新套件会不会被静默跳过"的唯一落点。
它一旦能被默认参数绕过，后面所有逐套件的守卫就都只是 policy 的守卫。

本文件三段，第三段是**临时的**：

1. 注册表形状：有条目、键与 `Suite.name` 同名、报错列出可用套件、`suite()` 返回顶部
   还是同一个对象（`eq=False` 之后只有身份相等可用）。
2. 转发壳契约：`_MODULE_LEVEL_READ_FUNCTIONS` 那六条模块级读函数必须全部不存在，
   而且这份清单与 `Suite` 类体里的读方法一一对应 —— 清单自己不完整时会红。
3. 漂移守卫 4 条：注册表里的 `superseded_by` / `retired` / `milvus_collection` /
   `required_categories` 与老副本（`evaluation/harness.py`、`tests/test_eval_dataset.py`）
   **同时存在，而读取的那一头还是老副本**（时效标记走 `harness.SUPERSEDED_BY`/`RETIRED`，
   `NON_CURRENT_FILENAMES` 由它们算出并喂给 `metrics`；集合名走 `harness.EVAL_COLLECTION`；
   类别下限走 `test_eval_dataset.REQUIRED_CATEGORIES`，`Suite.required_categories`
   目前零读者）。所以在 Task 2/3/15 把读取方换成注册表之前，往注册表这一侧加一对
   取代关系不会改变任何行为、也不会让任何测试变红 —— 而 `dataset.py` 注册表上方那句
   "Task 2 会把 harness 里那两份常量搬到这里"正是在指使贡献者改这一侧。
   这 4 条把窗口期堵住：两处内容一漂移就红。每条的**到期任务**写在它自己的 docstring
   里，到期那天把那条函数删掉而不是改它 —— 没写到期日的临时守卫是会活过自己使命的。
     · `superseded_by` / `retired` → Task 2（时效设定迁入套件）
     · `milvus_collection`         → Task 3（Milvus 集合按套件）
     · `required_categories`       → Task 15（Tier 0 守卫逐套件化）
"""
import pytest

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


# ==================== 漂移守卫（临时，到期即删） ====================


def test_superseded_by_still_matches_harness():
    """⏳ 临时守卫 —— **Task 2** 让读取方改吃 `Suite.superseded_by` 后把本函数删掉。

    现在打时效标记读的是 `harness.SUPERSEDED_BY`（ingest 里那段循环），注册表这份
    是没被读的第二副本。加一对取代关系只改注册表 → 行为不变、测试全绿、
    门禁材料被稀释（就是 harness 那段注释警告过的"库大了而非法文档没跟着变多"）。

    不要在 Task 2 之前把 `NON_CURRENT_FILENAMES` 改成从注册表推导 —— 那是 Task 2 的
    改动，它有它自己的评审。
    """
    from evaluation import harness

    assert dataset.suite("policy").superseded_by == harness.SUPERSEDED_BY, (
        "注册表的 superseded_by 与 harness.SUPERSEDED_BY 漂移了：Task 2 之前两处必须"
        "一起改，Task 2 之后删掉本守卫"
    )


def test_retired_still_matches_harness():
    """⏳ 临时守卫 —— **Task 2** 让读取方改吃 `Suite.retired` 后把本函数删掉。

    与上一条同一失败模式，只是另一半地面 truth：废止件的日期只改注册表的话，
    `no_answer` / `freshness` 类用例判的还是旧表。
    """
    from evaluation import harness

    assert dataset.suite("policy").retired == harness.RETIRED, (
        "注册表的 retired 与 harness.RETIRED 漂移了：Task 2 之前两处必须一起改，"
        "Task 2 之后删掉本守卫"
    )


def test_milvus_collection_still_matches_harness():
    """⏳ 临时守卫 —— **Task 3** 把集合名换成 `Suite.milvus_collection` 后删掉本函数。

    `harness.EVAL_COLLECTION` 仍是 Tier 1b 真正建的集合名。两处写分叉的代价不是
    "跑不起来"，而是评测悄悄建在另一个集合上：老集合留在实例里没人清，
    而新集合的数字看起来完全正常。
    """
    from evaluation import harness

    assert dataset.suite("policy").milvus_collection == harness.EVAL_COLLECTION, (
        "注册表的 milvus_collection 与 harness.EVAL_COLLECTION 漂移了："
        "Task 3 之前两处必须一起改，Task 3 之后删掉本守卫"
    )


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
