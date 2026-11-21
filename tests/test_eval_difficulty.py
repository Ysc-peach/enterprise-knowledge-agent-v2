"""`evaluation/difficulty.py` 的守卫（Task 13 抄句 / 干扰分组 / hard 下限，Task 14 重合率）。

为什么这一层单独存在：spec §7 把"这套语料是故意加难的"从形容词翻成三条**会红**的断言。
判不了红绿的"难度"就是一句宣传语 —— 所以本文件最重要的用例不是"真语料现在是绿的"，
而是"每一条都能被构造出红"（四条变异见 task-13-14 报告）。

五段：

1. **合成套件**：三条判据（文档不存在 / 数值相同 / 取不到数值）都必须能用一份
   临时语料造出来。只在真语料上断言的守卫等于"当前标注没坏"的一次性快照，
   下一个改标注的人根本看不到自己踩了哪一条。
2. **真语料断言（spec §7 第 1、2、3 条，硬门禁）**：全部只作用在 `manufacturing` 上。
   ⚠️ 抄句守卫**刻意不 gate policy**，这不是遗漏：spec §7 第 1 条原文写"仅 manufacturing"，
   而 policy 现有 4 条问句含自己 quote 的 ≥6 字连续片段（exp-028/058/078/083，
   共同点是那 6 字就是参数名本身）。policy 是校准尺、Task 16 要求它的数字逐字不变，
   所以本次只把这件事**报出来**（见报告"守卫查出但没修"一节），不改语料、不加会红的用例。
3. **"取不到数值"是判据而不是豁免**（Task 10-11 的 concern 1）：三条标注被机器否掉、
   退回不标（升温速率 ×2、外圆径向跳动），原因都是参数名先出现在动作句里、
   紧跟的 12 字窗口内没有数字。那种情况在本模块里是**一条问题描述**，
   既不是静默通过（那等于"没核过的标注算核过了"），也不是异常（那会让一次标注笔误
   冒充一次门禁失败）。
4. **hard 下限 20**：常量本身也被钉住 —— 把 `HARD_FLOOR` 调小来让缩减后的 hard 组过关，
   是这种守卫最省事的死法。
5. **接线（Ruling 21）**：`groups` 必须由 `run_tier1a` 放进结果、由 `report._difficulty_cells`
   读出来。这一段的用例两边同时判 —— 计划里没有任何一个任务负责把
   `split_groups` 接到测得的结果上，而没接上的话"干扰项值多少分"这个数**永远不会存在**，
   报告里那一格会永远写着"未测"，看上去像"还没人跑"。

Task 14 的重合率是**软指标**（spec §7 第 3 条：不判红绿），但它有一个必须能红的断言：
两套件的均值不相等。把分子写成"quote 和自己比"会让两套都是 1.0 —— 恒 1.0 的指标
比没有指标更坏，因为它看起来像一个结论。
"""

import itertools
import json

import pytest

from evaluation import dataset, difficulty, harness, report

# ==================== 合成语料 ====================

# 四份文档，覆盖 check_distractors 的每一条分支。数值都写在参数名之后 12 个归一字符内，
# 只有一个例外（paper-note）—— 那个例外就是 concern 1 的形状。
DOCS = {
    "tempering": (
        "## 6 工艺参数\n回火温度：545±10 ℃，保温 90 min\n"
    ),
    # 同参数**同数值**：标上去等于没有消歧压力（🔴 分组守卫要红的就是这一种）。
    "normalizing": (
        "## 6 工艺参数\n回火温度：545±10 ℃，正火卡沿用同一区间\n"
    ),
    # 同参数不同数值：合法的干扰项。
    "welding-al": (
        "## 6 工艺参数\n回火温度：320±8 ℃，高于此值母材过热\n"
    ),
    # 参数名出现在动作句里、后面 12 个归一字符内没有数字 —— 取不到值。
    "paper-note": (
        "## 6 工艺参数\n升温速率只写在现场纸条上，另见上一节\n回火温度：545±10 ℃\n"
    ),
    # 两份文档的动作段**逐字相同**、参数都在下一段的表行里、数值不同。
    # 归一后 "升温速率" 之后 13 个字符还没有数字：窗口 12 → None（守卫报"取不到"），
    # 窗口一旦放大到 20 → 各抓到下一段那个**属于另一个参数**的数字（545 / 320）
    # → "数值不同" → 一条根本没法核验的标注安静地通过检查。concern 1 的 fail-open 版本。
    "loose-a": (
        "## 动作段\n按升温速率爬坡，保温后出炉\n## 工艺参数段\n回火温度：545±10 ℃\n"
    ),
    "loose-b": (
        "## 动作段\n按升温速率爬坡，保温后出炉\n## 工艺参数段\n回火温度：320±8 ℃\n"
    ),
}


@pytest.fixture
def tmp_corpus(tmp_path):
    """临时目录里造一份"语料目录 + 用例文件"，返回一个 Suite。

    刻意不用注册表里的真套件：三条判据都要能被构造出来，
    而真语料里"数值相同"的那种标注恰恰是被机器筛掉的（不该由我塞进去）。
    """
    def _make(docs: dict, cases: list) -> dataset.Suite:
        corpus = tmp_path / "corpus"
        corpus.mkdir(exist_ok=True)
        for name, text in docs.items():
            (corpus / f"{name}.md").write_text(text, encoding="utf-8")
        cases_file = tmp_path / "cases.jsonl"
        cases_file.write_text(
            "\n".join(json.dumps(c, ensure_ascii=False) for c in cases), encoding="utf-8"
        )
        return dataset.Suite(
            name="synthetic", corpus_dir=corpus, cases_file=cases_file,
            milvus_collection="eval_synthetic",
            superseded_by={}, retired={}, required_categories=frozenset(),
        )

    return _make


def case(**kw) -> dict:
    """一条最小可用的判分用例；`distractor_doc` / `distractor_param` 由调用方加。"""
    base = {
        "id": "syn-001", "category": "policy_fact",
        "question": "这份回火卡要求的温度区间是多少",
        "expect": [{"doc": "tempering", "quote": "回火温度：545±10 ℃，保温 90 min"}],
        "must_refuse": False,
    }
    base.update(kw)
    return base


def suite_with(make_suite, *, cases, docs=None) -> dataset.Suite:
    return make_suite(DOCS if docs is None else docs, list(cases))


@pytest.fixture
def clean_suite(tmp_corpus):
    """标注合规的一份套件：干扰文档在、含该参数、数值不同。"""
    return suite_with(tmp_corpus, cases=[
        case(distractor_doc="welding-al", distractor_param="回火温度"),
    ])


@pytest.fixture
def same_value_suite(tmp_corpus):
    """🔴 干扰项是摆设：文档在、参数在，但数值和期望文档一模一样。"""
    return suite_with(tmp_corpus, cases=[
        case(distractor_doc="normalizing", distractor_param="回火温度"),
    ])


@pytest.fixture
def unlocatable_value_suite(tmp_corpus):
    """concern 1 的形状：期望文档里有参数名，但紧跟的窗口里没有数字 → 取不到值。"""
    return suite_with(tmp_corpus, cases=[
        case(expect=[{"doc": "paper-note", "quote": "升温速率只写在现场纸条上"}],
             distractor_doc="tempering", distractor_param="升温速率"),
    ])


@pytest.fixture
def refusal_with_annotation_suite(tmp_corpus):
    """该拒答的用例（`expect: []`）被标上干扰项 —— 分组守卫不许为此崩掉。"""
    return suite_with(tmp_corpus, cases=[
        case(expect=[], must_refuse=True,
             distractor_doc="welding-al", distractor_param="回火温度"),
    ])


@pytest.fixture
def missing_param_suite(tmp_corpus):
    """标了 distractor_doc 却没标 distractor_param —— 不许当成"没标注"放过去。"""
    return suite_with(tmp_corpus, cases=[case(distractor_doc="welding-al")])


@pytest.fixture
def unverifiable_annotation_suite(tmp_corpus):
    """🔴 窗口放大之后会**闭嘴**的那种标注（concern 1 的 fail-open 机器版本）。

    两份文档的"升温速率"都只在动作段里被提了一句、真正的数值在下一段的表行里、
    中间隔着 13 个归一字符。窗口 12 → 两边都读不到 → 守卫报"取不到数值"；
    窗口 20 → 两边各自抓到下一行**属于回火温度**的 545 / 320 → "数值不同" → 通过。
    那条标注从来没有被核验过，而报告上它算核验过了 —— 这是本项目最反对的一种绿。
    """
    return suite_with(tmp_corpus, cases=[
        case(expect=[{"doc": "loose-a", "quote": "回火温度：545±10 ℃"}],
             distractor_doc="loose-b", distractor_param="升温速率"),
    ])


@pytest.fixture
def empty_suite(tmp_corpus):
    return suite_with(tmp_corpus, cases=[])


# ==================== 1. 抄句阈值 ====================


def test_overlap_detects_six_char_run_only():
    """中文术语 2–4 字两边共现是正常的（"回火温度"必然都在），
    连续 6 字以上重合基本只能是抄的 —— 阈值就是这个理由，不是拍的。"""
    assert not difficulty.has_long_overlap("500 机打 PC 料该设多少模温", "模温：80±5 ℃")
    assert difficulty.has_long_overlap(
        "按工艺卡要求，回火温度应保持 520±10 ℃", "回火温度应保持 520±10 ℃"
    )


def test_overlap_threshold_is_exactly_six_chars():
    """阈值钉在 6：5 字的公共片段在真实语料里是**正常现象**，必须放行。

    为什么单独一条：`MIN_RUN` 改成 12 时上面那条会红（brief Step 4 的变异），
    但"改成 5"只有这条抓得到 —— manufacturing 实测最长连续重合正好停在 5 字
    （mfg-025/033/045/063 各一条），阈值往回收一格就把这四条一起判红。
    那个 6 不是拍的，是**量出来之后压在真实分布上面一格**的。
    """
    shared_5 = ("这个上下限区间是多少", "上下限区间：90 ℃")
    assert difficulty.has_long_overlap(*shared_5) is False, "5 字公共片段是术语共现，不是抄"
    assert difficulty.has_long_overlap(*shared_5, min_run=5) is True, (
        "上面那条之所以绿，是因为阈值真的把长度卡在 6 —— 把 min_run 收到 5 就会命中；"
        "两个方向一起断言，才排除『实现根本不看长度、恒返回 False』这种死法"
    )
    # 参数名本身就有 6 字时（mfg-056 改写前就是这个形状），问句原样说出它 = 抄句
    assert difficulty.has_long_overlap("回火温度上限不许超过多少度", "回火温度上限 | 90 | ℃")
    assert difficulty.MIN_RUN == 6, "阈值被改动过：spec §7 第 1 条的理由不再成立"


# ==================== 2. 参数后面的数值 ====================


def test_value_after_param_extracts_the_number():
    text = "回火温度：545±10 ℃，保温 90 min"
    assert difficulty.value_after_param(text, "回火温度") == "545"


def test_value_after_param_returns_none_when_the_parameter_is_absent():
    """参数名根本不在文档里 → None（不是 0、不是空串）：
    "没这个参数"和"参数是 0"是两件事，混成 0 会让分组守卫以为两份文档同值。"""
    assert difficulty.value_after_param(DOCS["welding-al"], "中性盐雾试验时长") is None


def test_value_after_param_returns_none_when_the_window_holds_no_number():
    """🔴 concern 1 的机器形状：动作句先提到参数名、紧跟的那 12 个字里没有数字。

    窗口是 12 个归一字符而不是"整篇文档"：放大窗口就会误抓到下一行的数字，
    于是"同参数同数值"这种摆设干扰反而通过检查（brief 的实现注释写的就是这件事，
    它的现场版本见下面 `test_distractor_check_stays_loud_...`）。
    """
    assert difficulty.value_after_param(DOCS["paper-note"], "升温速率") is None
    assert difficulty.value_after_param(DOCS["loose-a"], "升温速率") is None


def test_distractor_check_stays_loud_when_the_number_is_not_verifiable(
    unverifiable_annotation_suite
):
    """🔴 取不到数值时的两条出路都不许走：静默通过 = 放过了没人核过的 hard 名额。

    这条断言的重点不是消息措辞，而是**不许返回空列表**：空列表在这里的含义是
    "这条标注过了机器核验"，而它根本没通过（两份文档的升温速率值机器都没读到）。
    把实现里的窗口放大 → 这条当场红，而且红法是"守卫不说话了"。
    """
    problems = difficulty.check_distractors(unverifiable_annotation_suite)
    assert any("取不到数值" in m for m in problems), problems


# ==================== 3. 干扰分组校验（五条判据，一条比一条容易静默通过） ====================


def test_distractor_check_flags_missing_document(tmp_corpus):
    s = suite_with(tmp_corpus, cases=[case(distractor_doc="nope", distractor_param="回火温度")])
    assert any("不存在" in m for m in difficulty.check_distractors(s))


def test_distractor_check_flags_identical_values(same_value_suite):
    """🔴 这条防的是"干扰项是摆设"：标了 distractor_doc，但那份文档同参数同数值，
    等于没有消歧压力，hard 组的名额被白占。"""
    assert any("数值相同" in m for m in difficulty.check_distractors(same_value_suite))


def test_distractor_check_reports_unlocatable_value_as_a_problem(
    unlocatable_value_suite
):
    """🔴 "取不到数值"必须**报成问题**，两个方向都不许：

    * 静默通过 = 三条被机器否掉的标注（升温速率 ×2、外圆径向跳动）如果哪天被人
      重新标上去，守卫什么都不说，而 hard 组多了一条没核过的名额；
    * 抛异常 = 一次标注笔误冒充一次硬门禁失败（`report.py` 的退出码契约里
      "未捕获异常 = 1 = 废止文档被召回"，那是本项目最反对的失败形状）。
    """
    problems = difficulty.check_distractors(unlocatable_value_suite)
    assert any("取不到数值" in m for m in problems), problems


def test_distractor_check_flags_annotation_without_param(missing_param_suite):
    """只有 distractor_doc、没有 distractor_param 时**不许**比"文档里第一个数字"。

    实现上的理由：`value_after_param(text, None)` 归一后是空串，`find("")` 返回 0，
    于是两边都取到各自正文开头的数字 —— 一次"忘了填参数名"的标注能碰巧判成
    "数值不同"从而通过检查。那是 fail-open，而且是唯一一种没人会去查的绿。
    """
    problems = difficulty.check_distractors(missing_param_suite)
    assert any("没有 distractor_param" in m for m in problems), problems


def test_distractor_check_survives_annotation_on_a_refusal_case(
    refusal_with_annotation_suite
):
    """`expect: []`（该拒答）被标上干扰项时报问题，不许 IndexError。

    这条存在的理由和 concern 1 同源：守卫读的是"期望文档"，而拒答用例没有期望文档。
    冒未捕获异常 = 进程以 1 退出 = 在 `report.py` 的契约里冒充一次"废止文档被召回"，
    那是本项目最反对的一种红（`report.py` 的 `_arm_recall_of` / `_count_cell`
    全都在防同一件事）。
    """
    problems = difficulty.check_distractors(refusal_with_annotation_suite)
    assert problems, "拒答用例占了 hard 名额却没人说话"


def test_clean_annotation_passes(clean_suite):
    assert difficulty.check_distractors(clean_suite) == []


def test_unannotated_case_is_not_a_problem(tmp_corpus):
    """没填干扰标注的用例归 normal，**不校验**（spec §7 第 2 条：不要求每条都有干扰项）。"""
    assert difficulty.check_distractors(suite_with(tmp_corpus, cases=[case()])) == []


# ==================== 4. 分组与下限（真语料） ====================


def test_split_groups_splits_on_the_annotation(tmp_corpus):
    s = suite_with(tmp_corpus, cases=[
        case(id="syn-001"),
        case(id="syn-002", distractor_doc="welding-al", distractor_param="回火温度"),
    ])
    hard, normal = difficulty.split_groups(s)
    assert [c["id"] for c in hard] == ["syn-002"]
    assert [c["id"] for c in normal] == ["syn-001"]


def test_hard_group_meets_the_floor():
    hard, normal = difficulty.split_groups(dataset.suite("manufacturing"))
    assert len(hard) >= 20, "hard 组不足 20 条时，分组数字没有统计意义（spec §7）"


def test_the_floor_constant_is_the_spec_number():
    """下限本身也要被钉住。

    上面那条的失败信息里写着 20，但**把它改小就能过关** —— 而"hard 组够不够多"
    是整套难度证据的下限，不是一个可以由标注者自己定额度的人调的参数。
    同时钉住 24 这个数字离下限只有 4 条：这条守卫是活的，不是够不着的装饰
    （把 hard 组压到 19 就红，见变异 3）。
    """
    hard, _ = difficulty.split_groups(dataset.suite("manufacturing"))
    assert difficulty.HARD_FLOOR == 20, "下限被改动过：spec §7 第 2 条不再成立"
    assert len(hard) - difficulty.HARD_FLOOR < 10, (
        f"hard 组有 {len(hard)} 条而下限 20：这条守卫已经够不着了，"
        "该把下限提上去而不是留着骗人"
    )


def test_policy_suite_has_no_distractor_annotation():
    """policy 保持原样当校准尺。它若被标上干扰项，"逐字段相同"那条验收当场作废。"""
    hard, _ = difficulty.split_groups(dataset.suite("policy"))
    assert hard == []


# ==================== 5. 真语料的三条硬断言（spec §7 第 1/2 条） ====================

MFG = dataset.suite("manufacturing")


@pytest.mark.parametrize("mfg_case", MFG.cases(), ids=lambda c: c["id"])
def test_manufacturing_question_does_not_copy_its_own_quote(mfg_case):
    """抄句守卫（硬，仅 manufacturing）：问句里不许出现自己 quote 的 ≥6 字连续片段。

    判据的理由（spec §7）：问句一旦抄了答案句，命中的就是字符串匹配而不是检索，
    这条用例对检索什么都不证明 —— 而它recall@5 一定满分，看不出问题。
    """
    for exp in mfg_case.get("expect", []):
        assert not difficulty.has_long_overlap(mfg_case["question"], exp["quote"]), (
            f"{mfg_case['id']} 的问句含 quote 的 ≥6 字连续片段，"
            f"它测的是子串匹配不是检索：{mfg_case['question']!r} / {exp['quote']!r}"
        )


def test_manufacturing_distractor_annotations_are_all_verifiable():
    """分组守卫（硬，仅 manufacturing）：24 条标注逐条过三件事，问题列表必须是空的。

    非空 = 有人标了一份不存在的文档、同值的摆设干扰，或者一条"按表取不到值"的参数。
    这里不打印"通过了几条"，只把**全部问题**放进失败信息 —— 一次红要能一眼看完。
    """
    assert difficulty.check_distractors(MFG) == []


def test_hard_group_distractors_are_all_current_documents():
    """hard 组的干扰文档必须是**现行**文档（Task 10-11 concern 2 的可查版本）。

    理由不是洁癖：非现行文档在检索阶段就被剔除，把它标成干扰项等于占一个 hard 名额
    而完全不伤检索 —— 于是"hard 组比 normal 组差"这个结论的分母被稀释，
    而差值接近 0 时看不出原因。这条守卫在，将来读差值的人就能先排除这个解释。
    """
    illegal = [
        c["id"] for c in MFG.cases()
        if c.get("distractor_doc") and f"{c['distractor_doc']}.md" in MFG.non_current_docs
    ]
    assert not illegal, f"这些用例拿废止文档当干扰项，hard 名额被白占：{illegal}"


# 跨文档公共段（仅 manufacturing）。设计意图是"两份文档不共享一段可抄的正文"：
# 共享段让干扰项与答案句长得一样，recall 的差别就不再来自检索而来自排版。
# 唯一刻意保留的一处是**同一张卡号**在两版里都出现（Q/ABC-JX-064 Rev.）——
# 那不是正文，是文件编号，改不掉也不该改。
SHARED_RUN = 12
DELIBERATE_SHARED_PAIRS = {("cnc-turning-revB", "cnc-turning-revC")}


def _shared_doc_pairs(s: dataset.Suite, min_run: int = SHARED_RUN) -> set[tuple[str, str]]:
    """归一化后共享 >=min_run 字连续段的文档对。

    用 12-gram 集合求交而不是逐对字符 DP：25 份文档两两 DP 是几十亿次比较，
    而集合求交是线性的。归一化走 `dataset.normalize`（与抄句守卫同一套），
    否则一个全角逗号就能把一段公共正文拆成两截、守卫当场失明。
    """
    grams: dict[str, set[str]] = {}
    for path in s.corpus_files():
        norm = dataset.normalize(path.read_text(encoding="utf-8"))
        grams[path.stem] = {
            norm[i:i + min_run] for i in range(len(norm) - min_run + 1)
        }
    return {
        (a, b) for a, b in itertools.combinations(sorted(grams), 2)
        if grams[a] & grams[b]
    }


def test_manufacturing_documents_share_no_prose_except_the_recorded_pair():
    """🔴 公共段只许有**记录在案的那一对**，多一对少一对都红。

    为什么是等号而不是"不超过一处"：这条不变量此前只活在一份报告 prose 里，
    而 Task 10 追加注入探针句时就在两份文档里各写了一句"…没有书面变更，第 6 节仍按原…"
    （归一化后 12 字），prose 没跟着改、也没有任何用例会红 —— 一句"只有一处刻意保留"
    就这样变成了假话。判不了红绿的洁癖不是标准。

    刻意不 gate policy：那套语料是制度汇编，"本办法自 2025 年…施行"这类样板句
    在 220 对文档之间共享，是体裁而不是缺陷；拿同一把尺子量它只会得到一条恒红的守卫。
    """
    assert _shared_doc_pairs(MFG) == DELIBERATE_SHARED_PAIRS, (
        "跨文档公共段与记录在案的那一对不一致：多出来的是新写的重复正文，"
        "少掉的是有人改动了刻意保留的卡号 —— 两种都要改语料或改这份记录，不许静默"
    )


# ==================== 6. 重合率（Task 14：软指标，但它得有一个会红的断言） ====================


def test_overlap_ratio_is_question_normalised_not_quote_normalised():
    """分母必须是问句的 bigram 数 —— 它回答"问句里有多大比例是抄来的"。
    拿 quote 当分母会让短问句长答案的组合虚高。"""
    assert difficulty.overlap_ratio("模温多少", "模温：80±5 ℃") == pytest.approx(0.25, abs=0.2)


def test_overlap_ratio_denominator_is_the_question_not_the_quote():
    """🔴 上面那条 approx(0.25, abs=0.2) 其实**分不出分母**：两种写法都在带内
    （按问句 1/3=0.333、按 quote 1/6=0.167）。方向这东西不能靠一条宽容差的用例留着，
    所以这里用两个极端各钉一次。

    判据就是指标的定义本身：问句短、答案长时，"这句话是抄的吗"要看**这句话**里有
    多少来自答案；拿 quote 当分母的话，问句越长越像没抄，而那只反映答案抄得长。
    """
    long_quote = "模温：80±5 ℃，开机预热 30 min 后按表值执行，中途停机需重新升温"
    assert difficulty.overlap_ratio("模温", long_quote) == 1.0
    assert difficulty.overlap_ratio(
        "液压机那台的模具温度要不要在开机之前先升到表里那一栏的数值", "模温"
    ) < 0.1


def test_bigrams_are_cut_after_normalising():
    """bigram 是在**归一之后**切的：不归一就跨不过标点，quote 里一个顿号就能把
    一段抄句拆成两截，抄句守卫与重合率同时失明。"""
    assert difficulty.bigrams("回火温度：545") == {
        "回火", "火温", "温度", "度5", "54", "45"
    }
    assert difficulty.bigrams("模温") == {"模温"}
    assert difficulty.bigrams("模") == set()


def test_overlap_ratio_of_a_question_with_no_bigram_is_zero_not_crash():
    """这里**可以**返回 0.0（和 metrics 的"分母为 0 → None"相反），因为分母是问句自己：
    "一句提不出任何字符对的话抄了多少答案"有确定答案 —— 零。
    而 `suite_overlap` 那一层没有这种确定性，所以它给的是 None（见下面那条）。
    """
    assert difficulty.overlap_ratio("？？", "回火温度：545±10 ℃") == 0.0


def test_suite_overlap_is_symmetric_in_implementation():
    """🔴 变异目标：把分子写成 quote 自己和自己比 → 恒 1.0。
    这条用例断言"两套件的均值不相等"，恒 1.0 会相等。"""
    a = difficulty.suite_overlap(dataset.suite("policy"))
    b = difficulty.suite_overlap(dataset.suite("manufacturing"))
    assert a is not None and b is not None
    assert a != b
    # 刻意**不**断言 b < a：spec §7 第 3 条写明这条是软指标、不判红绿，
    # 而它的用途是"别人复跑能自己算出来"。把它变成方向性门禁，就等于从此没人敢改问句
    # ——改一句就可能撞线，而那一根线量的本来只是"有多少句子像答案"。


def test_suite_overlap_returns_none_for_empty_cases(empty_suite):
    """空用例集 → None，不是 0.0：报告里 0.0000 的意思是"问句一个都没抄"（最好的成绩），
    而真实意思是"这一套没有可算的用例"。与 `metrics.ratio` 同一条口径。"""
    assert difficulty.suite_overlap(empty_suite) is None


def test_suite_overlap_only_counts_cases_that_have_an_expect(tmp_corpus):
    """拒答用例（`expect: []`）不进分母 —— 它没有 quote，可比的比例是"无"，不是 0。

    把它算成 0 会让"补几条 no_answer"这种纯标注改动**压低**均值，
    而均值低 = "更难" —— 于是加五道拒答题就能把这套语料做得"看起来更难"。
    """
    s = suite_with(tmp_corpus, cases=[
        case(),
        case(id="syn-002", question="公司班车几点发车", expect=[], must_refuse=True),
    ])
    assert difficulty.suite_overlap(s) == difficulty.overlap_ratio(
        "这份回火卡要求的温度区间是多少", "回火温度：545±10 ℃，保温 90 min"
    )


def test_the_two_suites_overlap_means_are_reproducible_from_the_data():
    """报告里那一行必须还能由**任何人**用同一份数据算出来（spec §8 第 4 条）。

    这条不锁数值（数值随语料变），锁的是"均值确实等于逐条比值的算术平均"：
    把 `suite_overlap` 改成取 max、取中位数、或者只取第一个套件，
    报告里那句话就不再是"别人复跑能自己算出来"的证据了。
    """
    s = dataset.suite("manufacturing")
    values = [
        difficulty.overlap_ratio(c["question"], e["quote"])
        for c in s.cases() for e in c.get("expect", [])
    ]
    assert difficulty.suite_overlap(s) == pytest.approx(sum(values) / len(values))
    assert len(values) == sum(len(c.get("expect", [])) for c in s.cases())


# ==================== 7. 接线：groups 必须真的落到测得的结果里（Ruling 21） ====================
#
# 这一段是本次相对 brief 的**唯一增量**，也是这五个任务里最容易整段漏掉的一件事：
# 计划里 Task 13 只建 `split_groups`、Task 7 只让渲染层"结果里有就转录"，
# 中间那一棒（谁把子集指标放进 `tier1a`）没有任何任务负责。
# 漏掉的后果不是红，是一格永远写"未测"的报告 —— 而"未测"长得像"还没人跑"。


@pytest.fixture(scope="module")
def mfg_tier1a():
    """真跑一次 manufacturing 的 Tier 1a（实测约 2 秒），下面四条共用。

    为什么用真套件而不是合成夹具：接线要量的是**渲染层读的那几个键**，
    而键名对不对只有真生产者说得准。合成语料里 hard 组排在 normal 组后面与否
    由不得人，那种断言只会钉形状、钉不出"这一档真的分组了"。
    """
    return harness.run_tier1a(dataset.suite("manufacturing"), k=5)


@pytest.fixture(scope="module")
def policy_tier1a():
    """policy 的那一档：hard 组是空集，它是"不适用"那句话的唯一真值来源。"""
    return harness.run_tier1a(dataset.suite("policy"), k=5)


def _row_cells(lines: list[str], prefix: str) -> list[str]:
    """按行首标签取那一行的套件格子（丢掉行名列）。"""
    row = next(ln for ln in lines if ln.startswith(f"| {prefix}"))
    return [c.strip() for c in row.strip("|").split("|")][1:]


def test_run_tier1a_publishes_groups(mfg_tier1a):
    assert set(mfg_tier1a["groups"]) == {"hard", "normal"}
    for label in ("hard", "normal"):
        assert {"recall_at_1", "mrr", "samples"} <= set(mfg_tier1a["groups"][label]), label


def test_the_group_keys_are_the_ones_the_renderer_reads(mfg_tier1a):
    """🔴 生产者 ↔ 消费者的键名契约，一条用例同时判两边。

    渲染层读的是 `groups.hard.recall_at_1`，brief 写的形状是
    `{recall_at_1, mrr, samples}` —— 两边只要有一处改名，表格就安静地回到"未测"，
    而那一格看起来像一个还没人跑的档。所以这条不许写成"结果里有 groups 这个键"，
    必须让**渲染函数**吃这份真结果并吐出两个数来。
    """
    cells = report._difficulty_cells("manufacturing", {"tier1a": mfg_tier1a})
    assert report.UNMEASURED not in cells, cells
    assert report.NOT_APPLICABLE not in cells, cells
    assert cells[0] != cells[1], f"hard 与 normal 印成了同一个数：{cells}"


def test_groups_partition_the_graded_sample_exactly(mfg_tier1a):
    """两组必须**不重不漏**地覆盖整档：分母对不上，差值就是在比两件事。

    这条也顺手钉住"分组按标注、不按别的"：hard 条数必须等于 `split_groups` 的条数，
    于是将来有人往分组里加"按类别筛"之类的第二种条件，这里当场红。
    """
    groups, s = mfg_tier1a["groups"], dataset.suite("manufacturing")
    hard_cases, normal_cases = difficulty.split_groups(s)
    assert groups["hard"]["samples"]["graded"] == len(hard_cases)
    assert (groups["hard"]["samples"]["graded"] + groups["normal"]["samples"]["graded"]
            == mfg_tier1a["samples"]["graded"])
    assert (groups["hard"]["samples"]["refusal"] + groups["normal"]["samples"]["refusal"]
            == mfg_tier1a["samples"]["refusal"])
    assert len(hard_cases) + len(normal_cases) == len(s.cases())


def test_grouping_costs_no_extra_retrieval(monkeypatch):
    """🔴 分组不许多打一次检索。

    `groups` 的定义就是"同一批 retrieved 换个用例子集再算一遍"
    （`metrics.evaluate` 是纯函数，截前 k 名而已）。如果接线写成"再跑一次
    run_tier1a / 每题重检一次"，Tier 1a 的时间翻倍、`--mysql` 下 embedding 请求也翻倍，
    而报告里看不出任何区别 —— 于是下一个人会为了省时间把这一档关掉。
    """
    seen: list[str] = []
    real = harness._retrieve

    def counting(db, user, query, k):
        seen.append(query)
        return real(db, user, query, k)

    monkeypatch.setattr(harness, "_retrieve", counting)
    out = harness.run_tier1a(dataset.suite("manufacturing"), k=5)
    assert len(seen) == len(dataset.suite("manufacturing").cases()), (
        f"检索打了 {len(seen)} 次而用例只有 {len(dataset.suite('manufacturing').cases())} 条"
        " —— 分组在重复取数"
    )
    assert out["groups"]["hard"]["samples"]["graded"] == 24


def test_the_hard_group_is_measurably_harder(mfg_tier1a):
    """接线之后那个差值必须**不是 0**（派发书 Ruling 21 的第三件事）。

    这是结果层面的"干扰项不是摆设"：`check_distractors` 只保证标注在文字上不同值，
    它管不了检索 —— 完全可能两份同族文档差别大到关键词路照样把正确那块排在第一。
    现值：hard recall@1 0.2917（7/24）对 normal 0.4815（26/54），差 −0.1898。
    ⚠️ 这条红了**不许动阈值、不许重切分组**：那是语料的活（spec §7 末段）。
    """
    hard, normal = mfg_tier1a["groups"]["hard"], mfg_tier1a["groups"]["normal"]
    assert hard["recall_at_1"] is not None and normal["recall_at_1"] is not None
    assert hard["recall_at_1"] < normal["recall_at_1"], (
        f"hard 组 recall@1 {hard['recall_at_1']} 不低于 normal 组 {normal['recall_at_1']}："
        "干扰项没有真的在伤检索，报告里那个差值就是空话 —— 回工语料"
    )
    assert normal["recall_at_1"] - hard["recall_at_1"] >= 0.05, (
        "差值不足 0.05（hard 组一条题就是 1/24≈0.0417）：两条题以内的差"
        "在 24 条样本上就是抖动，不足以支撑『干扰项值多少分』这句话"
    )
    assert hard["mrr"] < normal["mrr"]


def test_policy_hard_group_is_empty_and_the_report_says_not_applicable(policy_tier1a):
    """"不适用"必须由生产者给的形状推出来，不是渲染层写死套件名。

    policy 的 hard 组是空集 → `metrics.evaluate` 的分母为 0 → recall@1 是 None 而不是 0.0
    → 渲染层据此回落到 `_has_distractors()` 那句"不适用（该套件无干扰标注）"。
    这一条同时防两个方向的错：把空集写成 0.0000（读起来像"policy 的干扰项全 0 分"），
    以及有人给 policy 补标注（校准尺一旦有标注，Task 16 的"逐字段相同"当场作废）。
    """
    hard = policy_tier1a["groups"]["hard"]
    assert hard["samples"]["graded"] == 0
    assert hard["recall_at_1"] is None and hard["mrr"] is None
    assert report._difficulty_cells("policy", {"tier1a": policy_tier1a}) == (
        report.NOT_APPLICABLE,) * 3
    assert policy_tier1a["groups"]["normal"]["recall_at_1"] is not None, (
        "hard 空不等于整档没测：normal 组照样必须有数"
    )


def test_the_overlap_row_is_filled_from_the_corpus_itself(sample_results_two_suites):
    """Task 14 的交付面（spec §8 第 4 条）：两套件的均值**同时出现**。

    这一格是表里唯一**不来自任何一档结果**的：它读语料与用例本身，所以 tier1a
    跑没跑它都有数 —— 也因此它必须逐字等于 `difficulty.suite_overlap` 的返回值
    （渲染层只做格式化，不许再算一遍、更不许拿别处的近似值冒充）。
    """
    lines = report._cross_suite_lines(sample_results_two_suites())
    cells = _row_cells(lines, "问句-quote 重合率")
    expected = [
        f"{difficulty.suite_overlap(dataset.suite(name)):.4f}"
        for name in ("policy", "manufacturing")
    ]
    assert cells == expected, f"表格那一格与函数返回值不一致：{cells} vs {expected}"
    assert cells[0] != cells[1], "两套均值相等 = 重合率根本没在区分两套语料"


def test_the_overlap_row_is_untested_for_an_unregistered_suite(sample_results_two_suites):
    """结果里出现注册表没有的名字（`--suite` 手误、第三套还没注册）→ 那一格"未测"。

    为什么不许抛：未捕获异常 = 进程以 1 退出 = 冒充一次"非现行文档被召回"
    （`report.py` 模块 docstring 的退出码契约）。也不许写 0.0000：
    那一格低=难，0.0000 会被读成"这套问句一句都没抄答案"，是最好的成绩。
    """
    results = sample_results_two_suites()
    results["suites"]["not-registered-yet"] = results["suites"].pop("manufacturing")
    results["requested_suites"] = ["policy", "not-registered-yet"]
    cells = _row_cells(report._cross_suite_lines(results), "问句-quote 重合率")
    assert cells[1] == report.UNMEASURED, cells
    assert cells[0] != report.UNMEASURED, "另一套件的数被一起带走了"
