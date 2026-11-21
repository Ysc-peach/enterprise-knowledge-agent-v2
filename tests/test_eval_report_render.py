"""报告渲染层的用例（重点是 Task 7 那张跨套件汇总表）。

为什么单开一个文件而不是塞进 `test_eval_mysql_backend.py`：那个文件的主题是
"后端可切真 MySQL"，它顺手用了渲染 API 来验证口径自报。本文件的主题完全不同 ——
**表格里那一格写的是什么**。两者混在一起的最坏后果是：改渲染的人要去理解全文的
后端语义，而它们唯一的共同点是都调了 `render_markdown`。

三条主张：

1. **不许有空格子**：留空和 0 分在 markdown 里长得一样，这是本项目已经踩过一次的坑
   （`evaluation/report.py` 的 `_skipped` 与 `run_all` 的 docstring 都记着它）。
   未测一律渲染成显式的 `未测`，不适用一律写明为什么不适用。
2. **一格都不能是编出来的**：拿不到的数字写 `未测`，不许用 `0.0000` 占位。
   Task 13/14 落地之后这条分成两种取数：重合率那一格由渲染层**现算**
   （`difficulty.suite_overlap` 只读语料与用例，见 `report._overlap_mean`），
   而 hard/normal 两行只**转录** Tier 1a 结果里的 `groups`（那一格要靠 `retrieved`，
   渲染层没有）。两种都不许在缺数时兜出一个数来。
3. **列 = 套件**：表格必须按结果里的套件生成列，而不是写死两列。
   只有一个套件的今天和有两个套件的 Task 9 之后，同一份代码要都对。
"""

from evaluation import dataset, difficulty, harness, report

# 行标签里那句"四臂"是个**可证伪的断言**，不是排版。
_CN_NUMERALS = ("零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十")


def _suite_cells(lines: list[str], prefix: str) -> list[str]:
    """按行首标签找到那一行，只返回**套件格子**（丢掉第一列的行名）。

    为什么必须逐格比：一行有 N 列，`"未测" in 那一行` 会被**别的列**满足，
    而"哪一列没数"恰恰是这张表唯一要回答的问题。
    但要说清楚 —— Mutation B（未测 → 0）当初滑过去的真实原因不是断言太宽，
    是**没有任何用例把 None 喂进"跑成了的那一档"**，于是 `_cell` 的未测分支一次都没被走到；
    补上那一格的用例见 `test_a_number_that_does_not_exist_inside_a_ran_tier_is_untested`。
    """
    row = next(ln for ln in lines if ln.startswith(f"| {prefix}"))
    return [c.strip() for c in row.strip("|").split("|")][1:]


def test_cross_suite_table_has_no_blank_cells(sample_results_two_suites):
    """留空和 0 分在 markdown 里长得一样 —— 这是已经踩过一次的坑。

    ⚠️ 计划里给的那句断言（`"  " not in ln.replace(" | ", "|")`）**守不住它自己声称的
    那件事**：一行全空的格子会渲染成 `| 标签 |  |  |`，而 `replace(" | ", "|")` 正好把
    那两个空格吃掉 —— 实测把 `UNMEASURED` 改成空串，这条照样绿。
    那句保留（它还能抓"一个格子里打了两个空格"这种排版错），
    真正钉住"不许留空"的是下面按格子切分的那一条。
    """
    md = report.render_markdown(sample_results_two_suites(tier1b=None), [])
    table = [ln for ln in md.splitlines() if ln.startswith("|")]
    assert all("  " not in ln.replace(" | ", "|") for ln in table)
    assert "未测" in md
    cells = [c.strip() for ln in table for c in ln.strip("|").split("|")]
    assert all(cells), f"表里有空格子：{[c for c in cells if not c]}"


def test_hard_normal_delta_is_rendered(sample_results_two_suites):
    md = report.render_markdown(sample_results_two_suites(groups=True), [])
    assert "hard − normal" in md


def test_overlap_row_is_labelled_as_difficulty_evidence(sample_results_two_suites):
    md = report.render_markdown(sample_results_two_suites(), [])
    assert "问句-quote 重合率" in md


def test_the_table_has_one_column_per_suite_in_results_order(sample_results_two_suites):
    """列必须由结果生成，不能写死 `policy` 与 `manufacturing` 两列。
    写死的话，Task 9 之前它凭空多一列"未测"，第三个套件出现时它少一列 ——
    两种情况下表格都在"说话"，而它说的是错的套件集合。"""
    lines = report._cross_suite_lines(sample_results_two_suites())
    header = lines[0]
    assert header.count("|") == 4                 # 标签列 + 两个套件列
    assert "`policy`" in header and "`manufacturing`" in header

    only_one = sample_results_two_suites()
    only_one["suites"] = {"policy": only_one["suites"]["policy"]}
    only_one["requested_suites"] = ["policy"]
    assert report._cross_suite_lines(only_one)[0].count("|") == 3


def test_every_row_label_from_spec_is_present(sample_results_two_suites):
    """spec §4.5 那八行一行都不许少。
    少一行不是"信息少一点"，是那一条主张从此没有交付面 —— 而表格是它唯一的出口。"""
    lines = "\n".join(report._cross_suite_lines(sample_results_two_suites()))
    for label in (
        "Tier 1a recall@5 / MRR",
        "Tier 1b 四臂 recall@1",
        "非现行文档泄漏",
        "重排 recall@1 收益",
        "问句-quote 重合率",
        "hard 组 recall@1",
        "normal 组 recall@1",
        "hard − normal",
    ):
        assert label in lines, f"跨套件表少了这一行：{label}"


def test_the_arm_count_in_the_row_label_is_the_real_arm_count(sample_results_two_suites):
    """行标签里那句"四臂"必须是**真的**四臂。

    为什么单独一条：格子是按 `harness.ARMS` 遍历出来的，标签不是。加第五臂时数字会
    自己变成五个格子，而标签仍然写"四臂" —— 这张表是别人唯一会读的那一处，
    条数说错比少一列更难被发现。本条测的不是渲染逻辑（上面几条测了），
    是"散文与取数不许分家"这条项目里已经立过的规矩。
    """
    lines = report._cross_suite_lines(sample_results_two_suites())
    label = next(ln for ln in lines if ln.startswith("| Tier 1b"))
    assert _CN_NUMERALS[len(harness.ARMS)] + "臂" in label, label


def test_a_suite_with_no_tier1a_renders_untested_not_zero(sample_results_two_suites):
    """🔴 那一格必须是"未测"，而且必须**按列**判。

    `0` 会被读成"泄漏 0 条，很干净"，`0.0000` 会被读成"recall 很差" ——
    两种都是把"没有数字"交付成一个数字。

    为什么逐格切而不是 `"未测" in 整段`：整段里别处总有"未测"（重合率那一行今天恒为
    未测），一句宽松的包含断言能把"泄漏格被写成 0"这种变异放过去 —— 实测就是这样。
    """
    results = sample_results_two_suites()
    results["suites"]["manufacturing"]["tier1a"] = None
    lines = report._cross_suite_lines(results)

    # 泄漏行：第一列是真的 0（跑过、干净），第二列是没跑 —— 两者必须写法不同
    assert _suite_cells(lines, "非现行文档泄漏") == ["0", "未测"]
    assert _suite_cells(lines, "Tier 1a recall@5") == ["0.9000 / 0.9000", "未测"]
    assert all("0.0000" not in ln for ln in lines), lines


def test_a_number_that_does_not_exist_inside_a_ran_tier_is_untested(
    sample_results_two_suites
):
    """🔴 Mutation B 的现场：档**跑成了**，但里面那个数本身是 None。

    上面那条只覆盖"整档 None"的短路分支，`_cell` 拿不到任何流量 —— 实测把
    `_cell` 的 None 分支改成 `"0.0000"`、把重排收益的兜底改成 `"+0.0000"` 时，
    原来那 12 条全绿（这就是"我的逐行断言太弱"的确切内容）。

    为什么这不是编出来的形状：`evaluation/metrics.py:8` 的口径是"分母为 0 返回
    None，不返回 0.0"，而 `recall_by_k` 的每个 k 都是独立调 `metrics.evaluate` 算的
    （`harness.py:593`）—— 某一档里判不上分母的用例集就是 None。
    `0.0000` 会被读成"检索很差"，`+0.0000` 会被读成"重排没收益"，
    而它们俩说的都是**没量过**这件事。
    """
    results = sample_results_two_suites()
    t1a = results["suites"]["policy"]["tier1a"]
    t1a["recall_at_k"] = None      # 分母为 0：metrics 给的是 None，不是 0.0
    t1a["mrr"] = None
    results["suites"]["policy"]["tier1b"]["arms"]["hybrid"]["recall_by_k"]["1"] = None

    lines = report._cross_suite_lines(results)
    assert _suite_cells(lines, "Tier 1a recall@5")[0] == "未测 / 未测"
    assert _suite_cells(lines, "Tier 1b 四臂")[0] == "0.9000 / 0.8500 / 未测 / 0.7500"
    # 收益行：减数缺失时**不许**退化成一个看起来像"重排白做了"的 +0.0000
    assert _suite_cells(lines, "重排 recall@1 收益")[0] == "未测"
    # 另一列不受影响：证明这些格子是按套件取的，不是整表兜底
    assert _suite_cells(lines, "Tier 1a recall@5")[1] == "0.9000 / 0.9000"
    assert all("0.0000" not in ln for ln in lines), lines


def test_a_leak_count_that_was_never_measured_is_untested_not_zero(
    sample_results_two_suites
):
    """泄漏格：None 是"没数出来"，0 是"查过、干净"，两者不能共用一个写法。

    这条在改之前是红的：那一格写的是 `str(... get("retired_leak_count") or 0)`，
    而 `or 0` 就是"未测 → 0"这个变异留在实现里的形态。边界说清楚：Tier 1a 这一档
    今天给不出 None（`metrics.evaluate` 是 `len(leaks)`），给不出 None 的是**同键的
    兄弟形状** `harness._skipped`（1b，`retired_leak_count=None`）—— 所以这条守的是
    渲染层的契约，不是复述一个已发生的故障：泄漏行是这张表里唯一的门禁行，
    它"看起来通过"不许来自一个没人查过的格子。
    """
    results = sample_results_two_suites()
    results["suites"]["policy"]["tier1a"]["retired_leak_count"] = None
    lines = report._cross_suite_lines(results)
    assert _suite_cells(lines, "非现行文档泄漏") == ["未测", "0"], lines


def test_the_leak_cell_and_the_gate_agree_on_every_unmeasured_shape(
    sample_results_two_suites
):
    """🔴 门禁判 3 的每一种形状，表格里那一格都必须同时写"未测"。

    为什么把两处放在**同一条**用例里：这次评审点出的正是两侧的不对称 ——
    渲染层早就为这个洞抽出了 `_count_cell`，而 `evaluate_gate` 用的是裸真值判断，
    于是同一次运行可以"报告里那格写 0（看着查过、干净）"而"退出码 0（看着通过）"，
    两边各自说谎还不互相拆台。分两处断言就会给"只修一边"留门，所以逐形状成对判。

    三种形状只有第一种是 `run_all` 现在产不出来的（整档没跑），
    后两种都是**会发生的**：`harness._skipped` 给 None，`metrics.ratio` 在分母为 0 时
    给 None 且 `leaks` 是空列表 —— 于是"泄漏 0"是一条与任何语料都无关的断言。
    """
    mutations = (
        ("整档没跑",
         lambda r: r["suites"]["policy"].__setitem__("tier1a", None)),
        ("泄漏计数不是数",
         lambda r: r["suites"]["policy"]["tier1a"].__setitem__("retired_leak_count", None)),
        ("一条用例都没判分",
         lambda r: r["suites"]["policy"]["tier1a"]["samples"].__setitem__("graded", 0)),
    )
    for label, mutate in mutations:
        results = sample_results_two_suites()
        mutate(results)
        lines = report._cross_suite_lines(results)
        assert _suite_cells(lines, "非现行文档泄漏") == ["未测", "0"], label
        assert report.evaluate_gate(results, []) == 3, label


def test_every_cell_of_an_all_unmeasured_result_is_untested_or_not_applicable(
    sample_results_two_suites
):
    """🔴 结构级覆盖：一份"什么都没有"的两套件结果，**每一行的每一格**都必须自证没有。

    这条是"逐行逐格"的写法而不是"再点三行"的写法，理由是 Task 13/14 还要往这张表
    里加行（重合率、分组数…）：按行名点断言的守卫对新行一律无效，新行落地那天就是
    一个没人看的空格子或者一个 `or 0`。这里遍历表格的数据行，
    加行 = 自动进入覆盖范围（`>= 8` 那一行保证今天这八行没被悄悄删掉）。

    改之前 `or 0` 这一类在 4 行里有防（泄漏 / 四臂 / 收益 / Tier1a），
    在 hard / normal / 差值这 3 行里完全敞开 —— 那三行只要写出一句
    `str(groups.get("hard") or 0)` 就能全表绿。
    """
    results = sample_results_two_suites(tier1b=None)
    for tiers in results["suites"].values():
        tiers["tier1a"] = None

    rows = [ln for ln in report._cross_suite_lines(results)
            if ln.startswith("|") and not ln.startswith("| 不变量") and "---" not in ln]
    assert len(rows) >= 8, f"跨套件表只剩 {len(rows)} 行了？"
    static = [ln for ln in rows if "问句-quote 重合率" in ln]
    for row in [ln for ln in rows if ln not in static]:
        cells = [c.strip() for c in row.strip("|").split("|")][1:]
        assert cells, row
        for cell in cells:
            assert cell in (report.UNMEASURED, report.NOT_APPLICABLE), (
                f"没有数字的一格必须写未测/不适用，实际写成 {cell!r}（{row}）"
            )
    # ⚠️ 那一行是**显式豁免**，不是漏网：Task 14 之后它是表里唯一一格静态取数的
    # （`report._overlap_mean` 读语料与用例，不读任何一档的结果），tier1a 没跑它照样
    # 有数、而且应该有数 —— spec §8 第 4 条要的就是这个。豁免的代价是把那一行
    # 单独钉三下，缺任何一下它就退化成"没人看的格子"：
    assert len(static) == 1, f"重合率必须只有一行：{static}"
    cells = [c.strip() for c in static[0].strip("|").split("|")][1:]
    assert all(c not in (report.UNMEASURED, report.NOT_APPLICABLE) for c in cells), cells
    assert all("0.0000" not in c for c in cells), (
        f"静态指标不许兜成 0.0000（这一格越低越难，0 是最好看的成绩）：{cells}"
    )
    assert cells[0] != cells[1], f"两套均值一样 = 这个指标没在区分两套语料：{cells}"


def test_the_difficulty_rows_are_pinned_by_row_label_and_column(
    sample_results_two_suites,
):
    """🔴 hard / normal / 差值三行要按**行名 + 列**钉死，不是整段包含。

    原来只有两条整段断言（`"hard − normal" in md`、`"语料需回工" in lines`）：
    把 normal 的数印到 hard 那一行、或者把差值算成 `normal - hard`，
    整段里那几个标签一个不少，全表照绿 —— 而这两件事恰好翻转这张表唯一的结论。
    夹具故意让 hard=0.7000、normal=0.9000（两个不同的数），换行就会红；
    差值写成 `-0.2000`，算反就红。
    """
    lines = report._cross_suite_lines(sample_results_two_suites(groups=True))
    assert _suite_cells(lines, "hard 组") == [report.NOT_APPLICABLE, "0.7000"], lines
    assert _suite_cells(lines, "normal 组") == [report.NOT_APPLICABLE, "0.9000"], lines
    assert _suite_cells(lines, "hard − normal") == [report.NOT_APPLICABLE, "-0.2000"], lines



def test_policy_renders_not_applicable_for_the_distractor_rows(sample_results_two_suites):
    """policy 的 hard/normal 两行写"不适用"，而且要把**为什么不适用**写出来。

    这条不是措辞洁癖：hard 组的定义是"有干扰标注的用例"，而 policy 的标注里没有
    `distractor_doc` 这个字段（spec §7 末段：policy 保持原样当校准尺）。
    写"未测"是假装有数字待补，写 0 是假装干扰项不值分 ——
    只有"不适用（该套件无干扰标注）"这句话能被复核（读一遍 cases.jsonl 就知道真假）。
    """
    lines = "\n".join(report._cross_suite_lines(sample_results_two_suites()))
    assert "不适用（该套件无干扰标注）" in lines


def test_difficulty_rows_take_their_numbers_from_results_not_from_a_guess(
    sample_results_two_suites
):
    """🔴 难度三行的取数方向：静态那行现算、要靠检索的那两行只转录。

    原版钉的是"取数路径**还没接通**、因此写成未测"。那句话在 Task 13/14 之后
    本身就成了一句假话，而留着它的代价不是"少测一件事"，是给下一个人发许可证：
    他看到表格里有数、守卫却说"这里该没数"，最省事的修法是把取数代码删掉。
    现在这条判三件事，每一件都还是"不许编数"：

      1. 重合率那一格**逐字等于** `difficulty.suite_overlap()` 的返回值 ——
         渲染层只做格式化，不许再算一遍、也不许拿别处的近似值冒充；
      2. 结果里没有 `groups` 时 hard/normal 必须回到"未测"：这一格要靠
         `retrieved`，而渲染层根本没有 —— 在这里现算等于用另一次检索的数字
         冒充这一档的成绩（`harness.run_tier1a` 才是它的生产者）；
      3. policy 那两格是"不适用"而不是未测：读得到 cases.jsonl，那是真的没有标注。
    """
    lines = report._cross_suite_lines(sample_results_two_suites())
    assert _suite_cells(lines, "问句-quote 重合率") == [
        f"{difficulty.suite_overlap(dataset.suite(n)):.4f}"
        for n in ("policy", "manufacturing")
    ], lines
    assert _suite_cells(lines, "hard 组") == [report.NOT_APPLICABLE, report.UNMEASURED]
    assert _suite_cells(lines, "normal 组") == [report.NOT_APPLICABLE, report.UNMEASURED]
    assert _suite_cells(lines, "hard − normal") == [report.NOT_APPLICABLE, report.UNMEASURED]
    assert "0.0000" not in "\n".join(lines), lines


def test_tier1b_leak_warning_is_in_the_report_but_not_in_the_exit_code(
    sample_results_two_suites
):
    """spec §7 第 5 条：Tier 1b 泄漏"非 0"时**报告里必须有这句警告**，
    而 `main()` 仍返回 0。断渲染结果、不断退出码 —— 退出码那半边由
    `tests/test_eval_suites.py::test_tier1b_leak_is_a_warning_not_a_build_failure` 守着。
    """
    results = sample_results_two_suites(tier1b_leak=2)
    md = report.render_markdown(results, [])
    assert "manufacturing.tier1b" in md
    assert "spec §4.4" in md, "警告必须自带出处，否则下一个人会'顺手'把它接进退出码"


def test_the_untested_section_names_the_suite(sample_results_two_suites):
    """未测清单要点名套件：只说"Tier 1b 没跑"，两套并排时读者不知道是哪一套没跑，
    也不知道另一套的数字能不能代表全部。"""
    md = report.render_markdown(sample_results_two_suites(tier1b=None), [])
    assert "policy / Tier 1b" in md
    assert "manufacturing / Tier 1b" in md


def test_identical_hard_and_normal_numbers_are_flagged_as_no_effect(
    sample_results_two_suites
):
    """spec §7 第 5 条：两组数字完全相同时必须附一句"干扰项未产生可测影响，语料需回工"。

    为什么这句要由渲染层写：`+0.0000` 单独躺在表里看上去就是"一个正常结果"，
    而它真正的意思是"这 20 条干扰标注白标了"。等人想起来解释，报告已经发出去了。
    """
    results = sample_results_two_suites(groups=True)
    group = results["suites"]["manufacturing"]["tier1a"]["groups"]
    group["hard"]["recall_at_1"] = group["normal"]["recall_at_1"] = 0.9
    lines = "\n".join(report._cross_suite_lines(results))
    assert "语料需回工" in lines, lines


def test_rendering_survives_an_empty_result_set():
    """`{"suites": {}}` 不许渲染成一张只有表头的表，也不许抛异常。
    空结果集是 `--suite` 过滤或注册表出问题的产物：报告在这里必须只说"没有数字"。
    画一张只有列名的表更坏 —— 它看起来像"这一档已经汇总过了"。"""
    md = report.render_markdown(
        {"backend": "sqlite", "suites": {}, "requested_suites": []}, []
    )
    assert "## 未测项" in md
    assert not [ln for ln in md.splitlines() if ln.startswith("|")], "空结果集不该画出表格"


# ==================== 一臂缺数不许带走整份报告（渲染层的 None 纪律） ====================


def _break_two_arms(results: dict) -> dict:
    """把 policy 那一套的 Tier 1b 弄成"两臂各缺一个数"的形状。

    这不是假想形状：`recall_by_k` 的每个 k 都是独立调 `metrics.evaluate` 算的，
    某个 k 的分母为 0 时那一格就是 None；而 `metrics.py:8` 的口径写死了
    "None，不是 0.0"。渲染层只防"整档 None"，就等于把这一档的内部缺失当成 TypeError。
    """
    arms = results["suites"]["policy"]["tier1b"]["arms"]
    arms["hybrid"]["recall_by_k"] = None                 # 整个键没了，不是空 dict
    arms["vector+rerank"]["recall_by_k"]["1"] = None     # 一格 None
    return results


def test_one_arm_with_a_missing_number_does_not_kill_the_cross_suite_table(
    sample_results_two_suites
):
    """跨套件表：一臂缺数 → 那一格未测，其余照旧，**不许抛异常**。"""
    lines = report._cross_suite_lines(_break_two_arms(sample_results_two_suites()))
    assert _suite_cells(lines, "Tier 1b 四臂")[0] == "0.9000 / 未测 / 未测 / 0.7500", lines


def test_one_arm_with_a_missing_number_does_not_kill_the_report(sample_results_two_suites):
    """分档正文（`_tier1b_lines`）同一条纪律。

    🔴 改之前这里是 `TypeError: 'NoneType' object is not subscriptable` ——
    一次缺数把**整份多套件报告**带走：`render_markdown` 抛异常 → 报告文件不写、
    退出码 1（未捕获异常）→ 而 1 在这个工具里专指"非现行文档被召回"。
    上面 `_suite_lines` 的 docstring 那句"一个档的失败不许抹掉另一个档的数字"
    在那一刻是假的，只有把 None 喂进去才测得出来。
    """
    md = report.render_markdown(_break_two_arms(sample_results_two_suites()), [])
    assert "套件 `manufacturing`" in md, "另一套件的数字被一起带走了"
    assert "套件 `policy`" in md
    assert "| hybrid | n/a | n/a | n/a |" in md, "整臂 recall_by_k 没了要逐格 n/a，不是崩"


def test_the_leak_warning_total_is_the_worst_arm_not_the_primary_one(
    sample_results_two_suites
):
    """🔴 警告里的"泄漏 N 条"必须与它自己列出的臂分解一致。

    改之前它取的是**主臂**（`hybrid+rerank`）的计数，而括号里的分解是遍历全部四臂
    数出来的 —— 于是漏在 vector 臂、主臂干净的那次运行印出来的是一句自相矛盾的话：
    "非现行文档被召回 0 条（臂：vector(3)）"。
    而"向量路没做时效过滤、混合臂挡住了"恰恰是这行本来要报的那个形状。
    取 max 而不是 sum：同一个文档在四臂里各漏一次是四次**检索**、一份**依据**，
    sum 会把"一臂漏 3"读成"泄漏恶化到 12"，那是把同一条消息调成四种音量。
    """
    results = sample_results_two_suites()
    for tiers in results["suites"].values():
        tiers["tier1b"]["retired_leak_count"] = 0
        tiers["tier1b"]["arms"]["hybrid+rerank"]["retired_leak_count"] = 0
        tiers["tier1b"]["arms"]["vector"]["retired_leak_count"] = 3

    warnings = report.leak_warnings(results)
    assert len(warnings) == 2, warnings
    for name in ("policy", "manufacturing"):
        line = next(w for w in warnings if w.startswith(f"{name}.tier1b"))
        assert "被召回 3 条" in line, line
        assert "vector(3)" in line, line
        assert "0 条" not in line, line


def test_a_leaking_primary_arm_still_warns_with_the_real_total(sample_results_two_suites):
    """反面对照：主臂自己漏的时候，总数就是主臂那个数（别为了 max 把 0 报成非 0）。"""
    warnings = report.leak_warnings(sample_results_two_suites(tier1b_leak=2))
    assert all("被召回 2 条" in w for w in warnings), warnings


# ==================== 散文不许替数据说话（constraint 6） ====================


def test_the_tier1b_heading_does_not_name_the_engine_itself(sample_results_two_suites):
    """🔴 标题里那句"（Milvus + bge-m3）"是一句**报告自己写的**口径断言。

    同一个声明就在下一行由 `_engine_lines` 从 `engine.vector_path` /
    `engine.embedding_model` 转录出来。两处各写一份，`--mysql` 与真 Milvus 都在的
    今天它们一致；哪天嵌入模型换了、或者那一档其实 skipped，
    标题仍然会说"Milvus + bge-m3"，而它下面一行写的是别的东西。
    本项目的既有规矩是"限定语只能由生产者生成"（`_engine_lines` 的 docstring），
    这里把同一规矩用到小标题上：换一个模型名，报告里不许再出现旧的那个。
    """
    results = sample_results_two_suites()
    for tiers in results["suites"].values():
        tiers["tier1b"]["engine"]["embedding_model"] = "some-future-embedder"
        tiers["tier1b"]["engine"]["vector_path"] = "stub（Milvus 没连上）"
    md = report.render_markdown(results, [])
    assert "bge-m3" not in md, "报告还在自己断言用的是哪个模型"
    assert "some-future-embedder" in md and "Milvus 没连上" in md, "口径仍须由 engine 块给出"


def test_the_saturated_recall_claim_is_derived_from_the_arms(sample_results_two_suites):
    """🔴 "`recall@5` 四臂都是满分"必须是**算出来的**，不是写死的。

    这句话躺在一句结论性的引用块里，而它断言的是本次运行的数据。
    夹具的 recall@5 就是 0.9（不是满分）—— 写死的那一版在此刻已经在说谎。
    """
    full = sample_results_two_suites()
    for tiers in full["suites"].values():
        for arm in tiers["tier1b"]["arms"].values():
            arm["recall_at_k"] = 1.0
            arm["recall_by_k"]["5"] = 1.0
    md_full = report.render_markdown(full, [])
    assert "全是满分" in md_full, md_full

    md_partial = report.render_markdown(sample_results_two_suites(), [])
    assert "四臂都是满分" not in md_partial and "全是满分" not in md_partial, md_partial

