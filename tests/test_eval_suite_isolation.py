"""套件贯穿（`run_all` 逐套件）与套件间隔离。

为什么单开一个文件：这两件事是同一个改动的两面。
`run_tier1a/run_tier1b` 从 Task 2 起就**能**收套件参数，但 `run_all` 一直在调用点写死
`dataset.suite("policy")` —— 参数能传和真的传了是两件事，只有这一层的用例能区分。

两条主张分别由两组用例守着：

1. **贯穿**：`run_all` 默认跑**全部注册套件**（不是 policy），结果形状按套件分层。
   默认值必须是"全部"：默认 policy 的话，新套件注册进来后 CI 照样全绿，却一条它的
   用例都没跑过 —— 本计划存在就是要防这个（spec 决策 D）。
2. **隔离**：每个套件各开一次 `eval_database`，而它的入口 `purge_eval_rows` 就是
   套件间不留残留的机制。SQLite 那条测不到（每次 `build_session_factory` 都是全新
   内存库，"上一轮残留"在这条路上不存在），所以第二条是**门控真 MySQL** 的。

桩函数一律返回 `skipped` 形状而不是真指标：真指标会把"数字对不对"的断言混进形状
测试里，于是数字一变就要来改这些与数字无关的用例。
"""

import os

import pytest
from sqlalchemy import select

from app.models.document import Document
from evaluation import dataset, harness, report


@pytest.fixture
def monkeypatch_all_tiers(monkeypatch):
    """把两档换成"只记录套件名"的桩，返回 `(s, k, backend)` 签名。

    做成 fixture 而不是模块函数：测试体就能写成 `monkeypatch_all_tiers(seen)`，
    真 `monkeypatch` 由 pytest 注入，不需要每个用例自己传。
    """

    def _install(seen: list) -> None:
        def tier1a(s, k=5, backend=None):
            seen.append(s.name)
            return {**harness._skipped("桩：本文件不测数字", s), "tier": "1a"}

        def tier1b(s, k=5, backend=None):
            seen.append(s.name)
            return harness._skipped("桩：本文件不测数字", s)

        monkeypatch.setattr(harness, "run_tier1a", tier1a)
        monkeypatch.setattr(harness, "run_tier1b", tier1b)

    return _install


# ==================== 1. 贯穿 ====================


def test_run_all_defaults_to_every_registered_suite(monkeypatch_all_tiers):
    """不给 --suite 就跑全部。默认值必须是"全部"而不是"policy" ——
    后者会让新套件在 CI 里静默不跑，而这正是本计划要防的那类错。"""
    seen = []
    monkeypatch_all_tiers(seen)
    report.run_all(backend=report.harness.EVAL_SQLITE)
    assert set(seen) == set(dataset.SUITES)


def test_run_all_honours_explicit_suite_selection(monkeypatch_all_tiers):
    seen = []
    monkeypatch_all_tiers(seen)
    report.run_all(suites=("policy",), backend=report.harness.EVAL_SQLITE)
    assert seen == ["policy"]


def test_results_shape_has_suites_key(monkeypatch_all_tiers):
    monkeypatch_all_tiers([])
    out = report.run_all(suites=("policy",), backend=report.harness.EVAL_SQLITE)
    assert set(out) == {"backend", "suites", "requested_suites"}
    assert set(out["suites"]["policy"]) == {"tier1a", "tier1b", "tier1b_skipped", "tier2"}


def test_requested_suites_records_what_was_actually_run(monkeypatch_all_tiers):
    """`requested_suites` 与 `suites` 的键必须是同一批名字。
    两份清单分开漂移的话，报告说"跑了 policy"而表里只有另一个套件的数据。"""
    monkeypatch_all_tiers([])
    out = report.run_all(suites=("policy",), backend=report.harness.EVAL_SQLITE)
    assert out["requested_suites"] == list(out["suites"])


def test_run_all_opens_one_database_lifecycle_per_suite(monkeypatch):
    """🔴 隔离的**实现形状**：每套件各开一次 `eval_database`，不是整轮共用一个库。

    上面几条都吃桩函数，所以看不出"库有没有各开各的"；而跨套件污染恰恰发生在这里 ——
    把 `eval_database` 提到循环外面（听着像优化：少建一次库）会让 A 的文档进 B 的
    关键词路，B 的 recall 变好，报告里看起来是进步。这条用例把那个提法变成红。
    """
    opened: list = []
    real = harness.eval_database

    def recording(backend, s):
        opened.append(s.name)
        return real(backend, s)

    monkeypatch.setattr(harness, "eval_database", recording)
    report.run_all(backend=report.harness.EVAL_SQLITE)
    # 名单来自注册表而不是点名 policy：Task 9 注册 manufacturing 之后这条会自动
    # 要求两次建库清库。写死 ["policy"] 的用例届时不会红 —— 那正是"加了套件却
    # 没人要求它独立建库"的漏法，所以这里连**次数与顺序**一起钉住。
    assert opened == list(dataset.SUITES)


def test_unknown_suite_name_is_rejected_not_defaulted(monkeypatch_all_tiers):
    """`run_all(suites=("nope",))` 必须报错，不能悄悄回落 policy。"""
    monkeypatch_all_tiers([])
    with pytest.raises(dataset.UnknownSuite, match="policy"):
        report.run_all(suites=("nope",), backend=report.harness.EVAL_SQLITE)


# ==================== 2. 隔离（门控真 MySQL） ====================


def _second_suite(tmp_path) -> dataset.Suite:
    """被污染的那一套：manufacturing 注册之后直接用注册表里那个。

    为什么现在不能用 `dataset.suite("manufacturing")`：那是 Task 9 的交付物，而这条
    守卫属于 Task 4 —— 拿一个还不存在的套件写测试，它只会以 UnknownSuite 的形态"红"，
    那种红什么都没守。所以这里现场造一份最小可用的第二套件（自己的语料目录、
    空时效表），它同样能证明"入口 purge 清的是**别人的**残留"。
    Task 9 之后本函数自动换成真套件，用例的断言不用改。
    """
    if "manufacturing" in dataset.SUITES:
        return dataset.suite("manufacturing")

    corpus = tmp_path / "residue_second"
    corpus.mkdir()
    (corpus / "residue-first-doc.md").write_text("残留检查用文档甲：额度 100 元。\n", encoding="utf-8")
    (corpus / "residue-second-doc.md").write_text("残留检查用文档乙：额度 200 元。\n", encoding="utf-8")
    cases = corpus.parent / "residue_cases.jsonl"
    cases.write_text(
        '{"id": "res-001", "category": "policy_fact", "question": "文档甲的额度是多少", '
        '"expect": [{"doc": "residue-first-doc", "quote": "额度 100 元"}]}\n',
        encoding="utf-8",
    )
    return dataset.Suite(
        name="residue_second",
        corpus_dir=corpus,
        cases_file=cases,
        milvus_collection="document_chunks_eval_residue",
        superseded_by={},
        retired={},
        required_categories=frozenset(),
    )


@pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1",
    reason="需要真实 MySQL：设 RUN_MYSQL_INTEGRATION=1 才跑",
)
def test_entry_purge_removes_a_previous_runs_residue(tmp_path):
    """🔴 入口 purge 被删掉时这条必须红。

    为什么值得单开一条门控用例：残留不会报错，它只会让 B 的关键词路多召回几份
    A 的文档 —— 在报告里表现为"B 的 recall 变好了"。脏库伪装成进步，
    是这套评测里最难发现的一种错。

    为什么不能写成"A 跑完再跑 B"：`eval_database` 的 `finally` 会清掉 A 自己的行，
    A 根本不留残留；**真实的残留来自上一轮崩在中途没走到 finally**，所以这里绕开
    收尾手动灌 A。SQLite 测不了这件事：每次 `build_session_factory()` 都是全新内存库，
    入口 purge 删不删都一样绿 —— 只有真 MySQL 的持久 schema 上它才有内容。
    """
    a, b = dataset.suite("policy"), _second_suite(tmp_path)
    factory = harness.build_session_factory(harness.EVAL_MYSQL)
    harness.purge_eval_rows(factory)
    harness.ingest(factory, a)          # 故意绕开 eval_database：把残留留下

    try:
        with harness.eval_database(harness.EVAL_MYSQL, b) as running:
            with running() as db:
                present = {name for (name,) in db.execute(select(Document.filename))}
        expected = {f"{n}.md" for n in b.corpus_names()}
        assert present <= expected, (
            f"B 的评测库里留着别的套件的文档：{sorted(present - expected)[:5]}"
        )
        assert present == expected, f"B 自己的语料没灌进去：{sorted(expected - present)[:5]}"
    finally:
        harness.purge_eval_rows(factory)
