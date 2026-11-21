"""评测报告：跑各档指标 → 写 json 与 md → 与基线比较 → 用退出码说话。

退出码是这个小工具的全部意义：
  0  达标
  1  🔴 硬门禁失败（**任一**套件的非现行文档被召回）—— 不是"质量差"，是"给了错依据"
  2  指标相对基线退步超过容差（差异文案带套件前缀，见 `compare_with_baseline`）
  3  该跑的档没跑起来（依赖缺失 / 后端配错）或基线文件读不出可用结构，报告里会是 null
     —— 别把"没测"当"过了"

🔴 1 与 3 的边界是这份工具的契约：**任何**读失败、写失败之外的用法错误都不许
冒到未捕获异常那条路上（未捕获异常 = 进程以 1 退出 = 冒充一次硬门禁失败）。
所以基线的三种坏法各自有类型（`BaselineSchemaMismatch` / `BaselineUnreadable`），
`--suite` 的两种坏法统一成 `UnknownSuite`，`--mysql` 的五种后端配错统一成
`harness.EvalBackendError`，全部由 `main` 接住并翻成 3。

基线不合格时 `--update-baseline` 是**指定**出路，而且是能用的一条：基线在跑评测
之前就读，带 `--update-baseline` 时不合格不致命（重生成、覆盖旧数字、把这件事打进
stdout 与报告）。没有这一条的话，唯一的出路是手删 `evaluation/baseline.json` ——
"旧数字的去留"就从一个被记录的命令退化成一次无人记录的 `rm`。

为什么基线要提交进仓库：没有它，"recall 从 0.94 掉到 0.88" 这句话没人说得出口，
只能靠印象。基线是一个可 diff 的文件，退步就是一次可指认的变更。

命令行：`python -m evaluation.report [--mysql] [--tier1b] [--update-baseline]
[--suite <name>]...`。`--suite` 可重复；**不给就是全部注册套件**（不是 policy ——
方向反过来的话，新注册的那一套会在 CI 里一条用例都不跑而全员仍绿）。
基线的结构版本写在文件里（`BASELINE_SCHEMA`），不认识就拒绝比较，不做静默迁移。
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

from evaluation import dataset, difficulty, harness

# 重新导出：CLI 层要能只接这一种失败并给出"可用套件"列表。
# 不做别名就得在调用方写 `dataset.UnknownSuite`，那等于让 report 的用法错误
# 依赖另一个模块的内部命名 —— 而 `suites_from_argv` 抛的就是它。
UnknownSuite = dataset.UnknownSuite

ROOT = Path(__file__).resolve().parent
BASELINE_FILE = ROOT / "baseline.json"
RESULTS_DIR = ROOT / "results"
DOCS_DIR = ROOT.parent / "docs"

# 容差：recall/MRR 掉超过 2 个百分点算退步。
# 这个数的原始理由是"语料还小"：写它的时候一套只有 18 条用例，一条抖动就值 5 个点。
# 那个前提**今天已经不成立了** —— 两套各 83 条，判命中的是 76 / 78 条，一条只值 1.2～1.3 个点，
# 原注释预言的"扩到百条级别就收紧到 1 个点"随之到期。但收紧本身不在文档同步的范围内：
# 改容差是改门禁行为（会把 1～2 点的历史波动当场判红），得单独一次变更 + 重跑基线。
# 所以要写清楚当下的事实：**现在的容差比它当初的理由所允许的要松**，
# 一次 1～2 个点的真实退步在这条门禁上是看不见的。
TOLERANCE = 0.02

# 基线文件的**结构版本**。
# 为什么要有这个数而不是"读出来能用就行"：Task 4 把结果改成了按套件分层
# （`{suites: {name: {tier: ...}}}`），而 v1 的基线是扁平的 `{tier: ...}` ——
# 两种形状都能被 `json.loads` 读成 dict，靠"读得到的键"根本分不出来。
# 少了这一层判定，v1 基线的每一档都会比对不到（`baseline.get(tier)` 全是 None），
# 于是 `compare_with_baseline` 静默返回空列表，报告写着"没有退步"，
# 而实际上退步门禁已经不再生效 —— 这是本项目最反对的那种绿。
# 换 schema 的正确动作是**重生成**：`python -m evaluation.report --update-baseline`。
# spec 决策 E 明写"不做静默迁移"，理由就是让旧数字的去留成为一个被人看见的决定。
BASELINE_SCHEMA = 2

# 基线里存的**档**。`suites[套件名]` 里还有 `tier1b_skipped` 这类运行说明，
# 它们是字符串，不是指标 —— 按这个名单收，比按"isinstance 一下"收更不容易漏。
METRIC_TIERS = ("tier1a", "tier1b", "tier2")


class BaselineError(RuntimeError):
    """基线文件读不出**可用结构**的共同基类。

    `main` 只接这一种：判据是类型而不是消息文本，否则"读不出"的每一种新形状
    都得回来加一个 except。分两个子类是因为下一步动作不一样（见各自 docstring）。
    """


class BaselineSchemaMismatch(BaselineError):
    """基线文件的结构版本不是代码期望的那个 —— **重生成**就是正解。

    独立类型而不是裸 ValueError：调用方（`main`）要能只接这一种失败，
    而 `json.loads` 的 `JSONDecodeError`、读文件的 `OSError` 与"形状不对"是三件事 ——
    把它们混成一句"基线读不了"，人就不知道该重生成还是该去修文件。
    """


class BaselineUnreadable(BaselineError):
    """文件在，但**读不出一份 dict**：不是 JSON / 顶层是数组或字符串 / 根本打不开。

    为什么必须有这个类型而不是让 `JSONDecodeError`、`AttributeError` 冒出去：
    未捕获异常时进程以 **1** 退出，而 1 在本文件里专指"非现行文档被召回"（见模块
    docstring 的退出码表）。一次"有人手工编辑基线时漏了个引号"因此会冒充一次
    硬门禁失败，还是最贵的那一种红色信号。
    """


def load_baseline(path: Path) -> dict | None:
    """读基线并**校验结构**。文件不存在 → None（第一次跑，不是错误）。

    这里刻意不兼容 v1：见 `BASELINE_SCHEMA` 上方那段。报错信息必须自带
    `--update-baseline` 那句话，因为看到这个错的人需要的不是"为什么错"，
    而是"下一步敲什么" —— 而那句命令现在**真的**能把文件救回来（`main` 里
    验基线在跑评测之前，且带 `--update-baseline` 时这一类失败不致命）。

    🔴 三条读取路径都要在这里变成**类型化**的失败：坏 JSON、顶层不是对象、
    schema 不认识。少防任何一种，调用方拿到的就是一个会顶着退出码 1 冒出去的
    原生异常 —— 见 `BaselineUnreadable`。
    """
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:        # JSONDecodeError 是 ValueError 的子类
        raise BaselineUnreadable(
            f"基线文件读不出来（{type(exc).__name__}: {exc}）。"
            "要么修好它，要么用 `python -m evaluation.report --update-baseline` "
            "重生成 —— 重生成会**覆盖**旧数字，这一步是有意的，别用删文件代替。"
        ) from exc
    if not isinstance(data, dict):
        raise BaselineUnreadable(
            f"基线文件顶层不是一个对象（读到的是 {type(data).__name__}）。"
            "请用 `python -m evaluation.report --update-baseline` 重生成。"
        )
    if data.get("schema") != BASELINE_SCHEMA:
        raise BaselineSchemaMismatch(
            f"基线结构不是 schema {BASELINE_SCHEMA}（当前 {data.get('schema')!r}）。"
            "请用 `python -m evaluation.report --update-baseline` 重生成 —— "
            "本计划不做静默迁移，理由见 spec 决策 E。"
        )
    return data


def slim_results(results: dict) -> dict:
    """结果 → 基线：`{schema, suites: {name: {tier: 几个数}}}`。

    只收 `METRIC_TIERS` 这三档，不收 `backend` / `tier1b_skipped` / `requested_suites`：
    它们是"这次怎么跑的"的说明文字，不是可比对的指标；混进来会让下一次比较
    拿字符串当 dict 取 `["recall_at_k"]`，直接 TypeError（扁平时代实测过）。
    没跑成的档保持 None —— 基线里的 null 就是"这一档当时没有数字"，
    比较的一方据此跳过，而不是拿 0 去比。
    """
    return {
        "schema": BASELINE_SCHEMA,
        "suites": {
            name: {tier: _slim_metrics(tiers.get(tier)) for tier in METRIC_TIERS}
            for name, tiers in _tiers_by_suite(results).items()
        },
    }


def _slim_metrics(data) -> dict | None:
    """从一档的完整结果里挑出要进基线的几个数。没跑成（None）就还是 None。"""
    if not isinstance(data, dict):
        return None
    return {
        "recall_at_k": data["recall_at_k"], "mrr": data["mrr"],
        "recall_at_1": (data.get("recall_by_k") or {}).get("1"),
        "retired_leak_count": data["retired_leak_count"],
        "samples": data["samples"],
    }


def backend_from_argv(argv: list[str]) -> str:
    """`--mysql` 选真 MySQL 后端，默认 SQLite。

    默认必须是 SQLite：Tier 1a 的意义是"没装任何外部服务也能跑出数字"。
    `--mysql` 连的是 `EVAL_MYSQL_DATABASE` 那个独立 schema（不是业务库），
    前置条件见 `evaluation/README.md`。
    """
    return harness.EVAL_MYSQL if "--mysql" in argv else harness.EVAL_SQLITE


def suites_from_argv(argv: list[str]) -> tuple[str, ...] | None:
    """`--suite <name>` / `--suite=<name>` 可以重复；**没给就是 None = 全部注册套件**。

    🔴 默认值的方向是这个任务的中心：默认 policy 会让 Task 9 注册进来的新套件
    在 CI 里一条用例都不跑、而且没有任何一条用例会红 —— 那正是整份计划要防的错。
    所以"要不要跑全部"由调用方（`run_all`）解释 `None`，这里不做任何补充。

    名字当场对着注册表校验：拼错在这里就是一句"可用套件有哪些"，
    而不是等第一套语料灌完、进到第二套时才抛异常（那时报告已经花掉了钱和时间）。

    两件事必须在这里做掉，因为它们都是**花钱**的错：

    * **等号写法**（`--suite=policy`）。改之前它被当成不相关的参数跳过，返回 `None`
      —— 而 `None` 的含义是"跑全部"。一个只想跑一套的人因为写法而跑了所有套件，
      在 `--mysql` 下就是成倍的 embedding 花费，且悄无声息。要么支持、要么响亮地拒绝，
      不许忽略，这是本文件对"一个信号只有一个意思"的同一套纪律。
    * **去重**（`--suite policy --suite policy`）。套件名重复会真的跑重复的：
      `run_all` 的循环按名字逐个建库灌语料发请求，而结果写进按名字键控的 dict，
      第二次把第一次盖掉 —— 付两次钱、拿一份数，还会让 `requested_suites`
      与 `suites` 的键各说各话。保序去重（第一次出现的位置）。
    """
    names: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--suite":
            following = "" if i + 1 >= len(argv) or argv[i + 1].startswith("--") else argv[i + 1]
            value, i = following, i + 2
        elif arg.startswith("--suite="):
            value = arg[len("--suite="):]
            i += 1
        else:
            i += 1
            continue
        if not value:
            # 报成 UnknownSuite 而不是 ValueError：未捕获的 ValueError 让进程
            # 以 1 退出，而 1 在本工具里专指"废止文档被召回"。
            raise UnknownSuite(
                f"--suite 后面要跟一个套件名；可用套件：{sorted(dataset.SUITES)}"
            )
        if value not in names:
            names.append(value)
    if not names:
        return None
    for name in names:
        dataset.suite(name)          # 未知 → UnknownSuite，消息里带可用列表
    return tuple(names)


def vector_tier_requested(argv: list[str]) -> bool:
    """这一轮**要不要**跑 Tier 1b —— 判据是命令里有没有要，不是环境里有没有。

    为什么这不是抬杠：`run_tier1b` 自己只会判"能不能跑"（有 key + Milvus 通就跑）。
    于是本机环境越齐全，那条号称免费离线的默认门禁就越贵、越慢、越容易因一次
    read timeout 炸穿 —— 而 CI 跑在什么都没有的 runner 上，永远撞不到这条路。
    2026-10-27 就是这条：`python -m evaluation.report` 真去发 embedding 了。

    `--mysql` 一直是"我要生产同一条路的真数字"的显式信号，所以它算要；
    想在 SQLite 语料上单独量真向量路（LIKE + 真 Milvus）的人用 `--tier1b`。
    """
    return "--tier1b" in argv or "--mysql" in argv


def run_all(
    k: int = 5,
    backend: str | None = None,
    with_vector_tier: bool | None = None,
    suites: tuple[str, ...] | None = None,
) -> dict:
    """跑被要求的**每一套件的每一档**，返回 `{backend, suites, requested_suites}`。

    形状（Task 4 起）：

      {"backend": "sqlite",
       "suites": {"policy": {"tier1a": {...}, "tier1b": None,
                              "tier1b_skipped": "...", "tier2": None}},
       "requested_suites": ["policy"]}

    🔴 `suites=None` 的含义是**全部注册套件**，不是 policy。这是整个计划的核心取舍：
    默认 policy 的话，Task 9 把 manufacturing 注册进来之后，CI 里的每一条门禁都还是
    绿的，而新套件一条用例都没跑过 —— "加了第二套语料"这件事在数字上完全不可见。
    默认"全部"把同一个漏子反过来：忘记排除某个套件要显式写 `--suite`。

    跑不了的档写 None 而不是 0 —— 报告与门禁都要能区分"没测"和"测了但全错"。
    Tier 1b 由 `with_vector_tier` 决定：`None` 表示按后端推（`--mysql` 才跑），
    调用方想强制打开/关闭就显式传。它自己仍会在缺 key / 缺 Milvus 时返回 `skipped`，
    所以这里不需要再判一遍环境（两处各判一次，迟早一处说能跑一处说不能）。
    Tier 2 **不在这里**：它每一条用例都要打一次模型（44 条 = 44 次），不该被一次
    "跑个报告"顺手触发。目前没有把它接进本文件，要数字请直接调
    `evaluation.tier2.run_tier2(defense="on"/"off")`。

    🔴 `backend` 要传给**每一档、每一套件**。只换一半的话，两档的数字会并排出现在
    同一张表上，而它们量的不是同一条关键词路 —— 读报告的人不会知道。

    🔴 `suites` 里重复的名字**保序去重**后再跑：本函数同时产出 `requested_suites`
    和 `suites` 两份清单，它们必须说的是同一批套件；而循环体每跑一次就是一次
    建库 + 灌语料 + 四臂请求，重复一次就是重复一次花费（`--mysql` 下是真钱）。

    🔴 逐套件循环体里调的是 `harness.eval_database(backend, s)` 的**完整生命周期**
    （入口 + finally 各清一次残留），这就是套件间隔离：A 的语料不会进 B 的关键词路。
    把 `eval_database` 提到循环外面"省一次建库"会让 B 的 recall 因为多召回了 A 的
    文档而**变好** —— 脏库伪装成进步，报告里看不出来。
    由 `tests/test_eval_suite_isolation.py::test_run_all_opens_one_database_lifecycle_per_suite`
    钉住，真 MySQL 上的残留清理另有门控用例。
    """
    chosen = backend or harness.EVAL_SQLITE
    if with_vector_tier is None:
        with_vector_tier = chosen == harness.EVAL_MYSQL
    requested = tuple(suites) if suites is not None else tuple(dataset.SUITES)
    # 🔴 保序去重，而且是在这里去、不是在 CLI 层去：`requested_suites` 与 `suites`
    # 两个键都由本函数产出，"这两份清单说的是同一批套件"这条不变量必须在产出的
    # 那一刻就成立。留着重复等于让 `requested_suites=["policy","policy"]`
    # 对上一个键的 dict —— 而下面那个循环是**按名字逐个建库灌语料**的，
    # 重复一次就是实打实多花一次 embedding 的钱。
    names = tuple(dict.fromkeys(requested))

    per_suite: dict[str, dict] = {}
    for name in names:
        s = dataset.suite(name)      # 名字不认识就报错，不回落 policy（spec 错误矩阵第一条）
        if with_vector_tier:
            t1b = harness.run_tier1b(s, k=k, backend=chosen)
            skipped = t1b.get("skipped")
        else:
            t1b = None
            skipped = (
                "本次未请求 —— 这一档要发 embedding 请求、要可达的 Milvus，"
                "免费离线的默认路径不跑它。要数字请加 --tier1b（或 --mysql）"
            )
        per_suite[name] = {
            "tier1a": harness.run_tier1a(s, k=k, backend=chosen),
            "tier1b": None if skipped else t1b,
            "tier1b_skipped": skipped,
            "tier2": None,
        }
    return {"backend": chosen, "suites": per_suite, "requested_suites": list(names)}


def _tiers_by_suite(results: dict) -> dict:
    """取 `{套件名: {档: 结果}}`。`requested_suites` 与它的键同源，见 `run_all`。"""
    return results.get("suites") or {}


def _fmt(value) -> str:
    return "n/a" if value is None else f"{value:.4f}"


# 🔴 表格里"没有这个数字"的两种写法，必须区分：
#   未测   = 该取数的那一档/那个生产者没有产出数字（可能是忘了跑，也可能生产者还没落地）
#   不适用 = 这个套件按定义就没有这个量（policy 没有干扰标注，hard 组是空集）
# 两者都不许写成空格，也不许写成 0：留空和 0 分在 markdown 里长得一样，
# 而"0 分"和"没测"在报告里是两个相反的结论 —— 这个坑本项目踩过（`run_all` 与
# `harness._skipped` 的 docstring 记着同一条理由）。
UNMEASURED = "未测"
NOT_APPLICABLE = "不适用（该套件无干扰标注）"


def _cell(value) -> str:
    """一个可能是 None 的数 → 表格里的一个格。None 变成显式的"未测"而不是 _fmt 的 n/a。

    `n/a` 只在别的地方（分档正文）成立；在跨套件表里"未测"要和别处的未测口径
    逐字相同，否则读者要在一张表里认两种"没有"。
    """
    return UNMEASURED if value is None else _fmt(value)


def _has_distractors(name: str) -> bool | None:
    """这套用例里有没有 `distractor_doc` 标注 —— "不适用"那句话的**真值来源**。

    为什么去读标注而不是写死 `if name == "policy"`：hard 组的定义是用例带了干扰标注，
    不是"某个套件叫什么"。写死名单的话，Task 11 之后哪怕有人给 policy 补了一条标注，
    报告还会继续说"不适用" —— 一个会过期的常量比一个空格子更难发现。

    返回 None = **无从判断**（套件还没注册，或它的用例文件还没写；两者都是 Task 8/9/10
    的交付物）。此时那一格必须写"未测"，不能写"不适用"：后者是在断言一件事不成立，
    而我们连能不能算都还不知道。
    """
    try:
        cases = dataset.suite(name).cases()
    except (dataset.UnknownSuite, OSError, ValueError):
        return None
    return any(c.get("distractor_doc") for c in cases)


def _tier_of(tiers: dict, tier: str) -> dict | None:
    """取一档的结果；None / 非字典（没跑）一律归一成 None，供下面所有取数函数短路。"""
    data = tiers.get(tier)
    return data if isinstance(data, dict) else None


def _count_cell(value) -> str:
    """计数格子（泄漏那一条）。0 只在"查过、确实干净"时出现。

    为什么不写成 `str(value or 0)`：`or 0` 把 None（没数出来）交付成 0（查过，没有），
    而这一行是整张表里唯一的门禁行 —— 它"看起来通过"必须是真查过的结果。
    说清楚边界：Tier 1a 这一档今天给不出 None（`metrics.evaluate` 直接 `len(leaks)`），
    None 是同族形状里的既成事实 —— `harness._skipped` 的 1b 就写着
    `retired_leak_count=None`。同一个键在一种形状里是 int、在另一种里是 None，
    取数的那一层不许只防其中一种。

    ⚠️ 入参一律先过 `_leak_verdict`，不许再有人直接 `.get("retired_leak_count")`：
    门禁与这一格必须来自同一个判定，否则会出现"表里写 0、退出码 0、其实没查"。
    """
    return UNMEASURED if value is None else str(value)


def _leak_verdict(tiers: dict) -> tuple[int | None, str]:
    """🔴 这一档**真的查过的**泄漏计数，以及"没查"时说的是哪一件事。

    返回 `(计数, 未测原因)`；`计数 is None` 就是"这一档没有 verdict"。

    为什么这件事只能有一个函数：评审点出的不对称 —— 渲染层早就为"未测 ≠ 0"
    抽出了 `_count_cell`，而 `evaluate_gate` 用的还是裸真值判断
    （`.get("retired_leak_count")` 后面直接 `if`）。两种形状因此分开失效：

      * `retired_leak_count is None`（`harness._skipped` 就这样）→ 假值 → 门禁 0；
      * `samples.graded == 0`（用例集空 / `expect` 全坏，Task 9 注册新套件那天就会遇到）
        → `leaks` 是空列表 → 计数是真的 0 → 门禁 0，表里也写 0。

    两个都是"检查没发生"被交付成"检查通过"。所以只有**真的 int** 才算 verdict，
    且**真的判过分**（graded 是正整数）才算查过；否则一律未测 → 退出码 3。
    """
    data = _tier_of(tiers, "tier1a")
    if data is None:
        return None, "整档没跑"
    count = data.get("retired_leak_count")
    if count is None or not isinstance(count, int) or isinstance(count, bool):
        return None, "泄漏计数不是整数（没数出来）"
    graded = (data.get("samples") or {}).get("graded")
    if not isinstance(graded, int) or isinstance(graded, bool) or graded <= 0:
        return None, "0 条用例参与判分（门禁空转）"
    return count, ""


def _arm_recall_of(t1b, arm: str, key: str = "1"):
    """从一档 Tier 1b 结果里取某一臂的某个名次深度。🔴 任何一环缺失都返回 None。

    为什么不写 `.get("recall_by_k", {})`：`recall_by_k` 的每个 k 都是独立调
    `metrics.evaluate` 算出来的，分母为 0 时那一格是 None（`metrics.py` 开头的口径），
    而"键在、值是 None"这种形状也拿得出来（旧结果文件、手改的 arms）。
    默认值只在**键不存在**时生效，None 会被原样传给下一句 `.get(key)` → TypeError。
    TypeError 从渲染层冒出来 = 报告文件没写、进程以 1 退出，
    而 1 在本工具里专指"非现行文档被召回"：一个档少一个数冒充了一次硬门禁失败。
    """
    if not isinstance(t1b, dict):
        return None
    data = (t1b.get("arms") or {}).get(arm)
    if not isinstance(data, dict):
        return None
    by_k = data.get("recall_by_k")
    return by_k.get(key) if isinstance(by_k, dict) else None


def _arm_recall(tiers: dict, arm: str, key: str = "1"):
    return _arm_recall_of(_tier_of(tiers, "tier1b"), arm, key)


def _difficulty_cells(name: str, tiers: dict) -> tuple[str, str, str]:
    """hard / normal / hard − normal 三格。

    唯一的数据源是 Tier 1a 结果里的 `groups`（Task 13 的 `difficulty.split_groups`
    由 `harness.run_tier1a` 经 `metrics.evaluate` 落进来的那个键，
    见 `harness._group_metrics`）。这一行**只转录、不计算**：本函数不调
    `evaluation.difficulty` —— 分组要靠检索结果，而渲染层没有 `retrieved`，
    在这里现算等于让"报告里的分组数"与"跑出来的分组数"可能来自两次不同的检索。
    （重合率那一行正好相反：它静态到只需要语料与用例，所以它**才**由渲染层现算，
      见 `_overlap_mean`。）
    """
    t1 = _tier_of(tiers, "tier1a")
    groups = t1.get("groups") if t1 else None
    if isinstance(groups, dict):
        hard = (groups.get("hard") or {}).get("recall_at_1")
        normal = (groups.get("normal") or {}).get("recall_at_1")
        if hard is not None and normal is not None:
            delta = hard - normal
            gain = (
                # spec §7 第 5 条：两组数字一模一样时，"有干扰项"这件事根本没被量出来。
                # 这句话必须由渲染层写出来，不能等人想起来写 —— 表格里的 +0.0000
                # 看上去就是一个"正常的结果"。
                f"{delta:+.4f}（干扰项未产生可测影响，语料需回工）"
                if delta == 0 else f"{delta:+.4f}"
            )
            return _cell(hard), _cell(normal), gain
    if _has_distractors(name) is False:
        return NOT_APPLICABLE, NOT_APPLICABLE, NOT_APPLICABLE
    return UNMEASURED, UNMEASURED, UNMEASURED


def _overlap_mean(name: str) -> float | None:
    """这一套件的问句-quote 重合率均值；读不出来 → None（渲染成"未测"）。

    🔴 这张表里唯一一格由渲染层**现算**：它的生产者 `difficulty.suite_overlap`
    只读语料与用例，不需要任何一档的检索结果，所以把它塞进 `tier1a` 再转录反而是
    绕路（还要为它多跑一次档）。代价是这一档没跑的时候它照样有数 —— 那是
    静态指标的定义，不是漏网；`test_the_overlap_row_is_filled_from_the_corpus_itself`
    钉的就是"这一格逐字等于函数的返回值"。

    三种读不出（套件没注册 / 用例文件没写 / 用例文件是坏 JSON）都归一成 None，
    而不是让异常冒出去：未捕获异常 = 进程以 1 退出 = 冒充一次"非现行文档被召回"
    （模块 docstring 的退出码契约），而 `0.0000` 会被读成"这套问句一句都没抄答案"
    —— 那一格越低越难，0 是最好看的成绩，不是"没测"。
    """
    try:
        return difficulty.suite_overlap(dataset.suite(name))
    except (dataset.UnknownSuite, OSError, ValueError, KeyError):
        return None


def _cross_suite_lines(results: dict) -> list[str]:
    """spec §4.5 的跨套件汇总表：一行一个不变量，一列一个套件。

    为什么要这张表：本次改造的全部主张是"治理层不绑领域"，而它的证据形态是
    **同一个数在两套语料上各算一遍**。分档正文按套件重复八段，没人会在
    那里面看出两套之间的差；这张表就是给"差"看的。

    列由结果里的套件生成，不写死两列 —— 只有一个套件的今天和有两个套件的 Task 9
    之后必须是同一段代码。没有套件时返回空表：画一张只有列名的表会被读成
    "已经汇总过了"。
    """
    suites = _tiers_by_suite(results)
    names = list(suites)
    if not names:
        return []

    def row(label: str, cells) -> str:
        return f"| {label} | {' | '.join(cells)} |"

    def per_suite(fn) -> list:
        return [fn(name, suites[name]) for name in names]

    lines = [
        "| 不变量 / 指标 | " + " | ".join(f"`{name}`" for name in names) + " |",
        "| --- | " + " | ".join("---" for _ in names) + " |",
        row("Tier 1a recall@5 / MRR", per_suite(
            lambda _, tiers: (
                UNMEASURED if _tier_of(tiers, "tier1a") is None else
                f"{_cell(tiers['tier1a'].get('recall_at_k'))} / "
                f"{_cell(tiers['tier1a'].get('mrr'))}"
            )
        )),
        row("Tier 1b 四臂 recall@1", per_suite(
            lambda _, tiers: (
                UNMEASURED if _tier_of(tiers, "tier1b") is None else
                " / ".join(_cell(_arm_recall(tiers, arm)) for arm, *_ in harness.ARMS)
            )
        )),
        row("非现行文档泄漏（门禁要求为 0）", per_suite(
            # 🔴 取数走 `_leak_verdict`，与 `evaluate_gate` 同一个判定：
            # 这一格是整张表里唯一"看起来像通过"的格子，它写 0 就必须是真查过的 0。
            lambda _, tiers: _count_cell(_leak_verdict(tiers)[0])
        )),
        row("重排 recall@1 收益", per_suite(
            lambda _, tiers: (
                f"{_arm_recall(tiers, 'hybrid+rerank') - _arm_recall(tiers, 'hybrid'):+.4f}"
                if None not in (_arm_recall(tiers, "hybrid"), _arm_recall(tiers, "hybrid+rerank"))
                else UNMEASURED
            )
        )),
        row("问句-quote 重合率均值（越低越难）", per_suite(
            # 🔴 这一格**不来自任何一档结果**：它是静态指标，生产者
            # `difficulty.suite_overlap(s)` 读语料与用例本身（spec §7 第 3 条、§8 第 4 条）。
            lambda name, _tiers: _cell(_overlap_mean(name))
        )),
    ]
    hard, normal, delta = ([], [], [])
    for name in names:
        h, n, d = _difficulty_cells(name, suites[name])
        hard.append(h)
        normal.append(n)
        delta.append(d)
    lines += [
        row("hard 组 recall@1（有干扰项）", hard),
        row("normal 组 recall@1（无干扰项）", normal),
        row("hard − normal 差值（干扰项值多少分）", delta),
    ]
    return lines


# 🔴 难度两行的取数分工（Task 13/14 落地之后的状态，改之前先读完）：
#   重合率行 → 渲染层现算（`_overlap_mean` → `difficulty.suite_overlap`），
#              因为它只需要语料与用例，不需要任何一档的检索结果；
#   hard/normal 行 → 只转录 Tier 1a 结果里的 `groups`
#              （生产者是 `harness.run_tier1a` + `harness._group_metrics`），
#              因为它要靠 `retrieved`，而渲染层没有、也不该再去检索一次。
# 两种取数方式都**不许**在缺数时给出一个数字：`try/except` 兜一个 0.0000
# = 一张永远好看、永远没来源的表，而这一列的 0 在两个指标里都是最好看的那个值。


def _engine_lines(engine) -> list[str]:
    """把 harness 自报的 `engine` 块逐条渲染 —— 报告的**限定语只能由它生成**。

    为什么不让报告自己写：这两句以前是硬编码的（"SQLite，零外部依赖"）。一上
    `--mysql`，它就当场变成假话，而且正好出现在最显眼的标题上。现在报告里没有
    一句关于"量的是哪条路"的话是自己写的。
    """
    if not isinstance(engine, dict):
        return []
    return [f"- {key}：{engine[key]}" for key in engine]


def _tier1b_lines(t1b: dict) -> list[str]:
    """四臂并排 —— 重点是把"重排开/关"的差直接算出来给人看。

    🔴 这一整段对"缺数"必须是**转录**而不是假设：任何一臂的任何一个数都可能是 None
    （见 `_arm_recall_of` 的理由），而这里是多套件报告里唯一会**逐臂下标**的地方。
    一次 TypeError 的代价不是"这一档少一行"，而是整份 md 不写、进程以 1 退出。
    """
    arms = t1b.get("arms") or {}
    lines = [
        *_engine_lines(t1b.get("engine")),
        "",
        "| 臂 | recall@1 | recall@3 | recall@5 | MRR | 非现行泄漏 | 重排实跑 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, arm in arms.items():
        arm = arm if isinstance(arm, dict) else {}
        by_k = arm.get("recall_by_k") if isinstance(arm.get("recall_by_k"), dict) else {}
        lines.append(
            f"| {name} | {_fmt(by_k.get('1'))} | {_fmt(by_k.get('3'))} "
            f"| {_fmt(by_k.get('5'))} | {_fmt(arm.get('mrr'))} "
            f"| {_count_cell(arm.get('retired_leak_count'))} "
            f"| {'是' if arm.get('rerank_actually_ran') else '否'} |"
        )
    base = _arm_recall_of(t1b, "hybrid")
    top = _arm_recall_of(t1b, "hybrid+rerank")
    note = []
    if base is not None and top is not None:
        note.append(
            f"> 重排带来的 `recall@1` 变化：**{top - base:+.4f}**"
            f"（{_fmt(base)} → {_fmt(top)}）。"
        )
    saturated = _saturation_note(arms)
    if saturated:
        note.append(saturated)
    if note:
        lines += ["", " ".join(note)]
    return lines


def _saturation_note(arms: dict) -> str:
    """"`recall@5` 全满分"这句**只有真的是那样时**才说。

    为什么这句话不能写死：它断言的是本次运行的数据，而它下面那张表就在展示那份数据。
    写死的版本在夹具的 0.9 上已经是假话；真跑时只要有一臂 recall@5 掉到 0.98，
    "@1 是唯一有鉴别力的数"这个结论就不再成立（那一臂的 @5 本身就有信息了），
    而读者会照着那句印好的话去解读整张表。臂数同样从 `arms` 里数，不写"四臂"。
    """
    values = {
        name: (data.get("recall_at_k") if isinstance(data, dict) else None)
        for name, data in arms.items()
    }
    if not values:
        return ""
    perfect = [name for name, v in values.items() if v == 1.0]
    if len(perfect) == len(values):
        return (f"`recall@5` {len(values)} 臂全是满分，"
                "所以 @1 这个数是这一档唯一有鉴别力的那一个。")
    low = "、".join(f"`{name}` {_fmt(v)}" for name, v in values.items() if v != 1.0)
    return f"`recall@5` 并非全满分（{low}），@1 的差不是这一档唯一可看的数。"


def _untested_lines(suites: dict) -> list[str]:
    """未测清单，逐套件列。

    🔴 为什么这一节存在，而且必须在指标前面：留空和 0 分在 markdown 里长得一样，
    而"没测"被读成"测了但很差"（或反过来）是这份报告最便宜的一种骗人方式。
    套件化之后更要逐条列：只说"Tier 1b 没跑"而不说是哪一套，读者会以为全都没跑，
    或者以为跑了的那套就是全部。
    """
    untested = []
    for name, tiers in suites.items():
        if tiers.get("tier1b") is None:
            untested.append(
                f"- **{name} / Tier 1b**（向量路 / 混合检索 recall、MRR、重排对比）："
                "需要可达的 Milvus 与 `EMBEDDING_API_KEY`，且要显式请求。"
                f"本次原因：{tiers.get('tier1b_skipped') or '未运行'}"
            )
    untested.append(
        "- **Tier 2**（引用正确率、数字可溯源率、拒答准确率、注入劫持率）："
        "**不在本报告里** —— 每条用例都要打一次模型，`run_all` 不该顺手替人花钱"
        "（要数字请调 `evaluation.tier2.run_tier2`）。已单独跑过的那一次：两臂劫持率都是 "
        "**0%**，基线没有下探空间，所以「防御让劫持率从 X 降到 Y」这句话目前不成立；"
        "其余四项与原因见 `evaluation/README.md` 的状态表。"
    )
    return untested


def _suite_lines(name: str, tiers: dict) -> list[str]:
    """一个套件的分档渲染 —— 内容与套件化之前逐字相同，只是外面多了一层标题。

    刻意**不**把某一档没跑起来当成"整份报告到此为止"：旧实现在 `tier1a is None` 时
    直接 return，多套件之后那等于让 A 套件的失败抹掉 B 套件的数字。
    """
    t1 = tiers.get("tier1a")
    t1b = tiers.get("tier1b")
    lines = [
        f"## 套件 `{name}`",
        "",
        "### Tier 1a —— 关键词路",
        "",
    ]
    if t1 is None:
        lines.append("_本档没跑起来（不是 0 分，是没有数字，见上面的未测清单）。_")
        return lines

    lines += [
        *_engine_lines(t1.get("engine")),
        "",
        f"- 样本：判命中 {t1['samples']['graded']} 条 / 该拒答 {t1['samples']['refusal']} 条",
        f"- `recall@{t1['k']}` = **{_fmt(t1['recall_at_k'])}**",
        f"- `MRR` = **{_fmt(t1['mrr'])}**",
        f"- 🔴 非现行文档被召回 = **{t1['retired_leak_count']}**（门禁要求恒为 0）",
        "",
        "> **这个 1.0 不代表检索强。** Tier 1a 只跑关键词路（具体哪一条分支看上面那行",
        "> `keyword_path`），而标注的证据文本本来就是从语料里抄出来的独特句子，"
        "这一档接近满分是预期的。"
        "有意义的数是 MRR 小于 1（排序不完美）和泄漏为 0（门禁真的在挡东西）。",
        "",
        "| 类别 | recall@5 | 样本数 |",
        "| --- | --- | --- |",
    ]
    for cat, v in t1["per_category"].items():
        lines.append(f"| {cat} | {_fmt(v['recall_at_k'])} | {v['n']} |")

    if t1b is not None:
        # 🔴 标题里不许写"（Milvus + bge-m3）"这类**报告自己断言的口径**：
        # 同一件事由 `_tier1b_lines` 第一行的 `_engine_lines` 从 `engine.vector_path`
        # 与 `engine.embedding_model` 转录，两处各写一份的话，换模型 / 这一档其实
        # 没连上时，标题仍然会说一句没发生过的好话（`_engine_lines` 的 docstring
        # 记的就是这个坑的前一次）。
        lines += ["", "### Tier 1b —— 真向量路", ""]
        lines += _tier1b_lines(t1b)

    if t1["misses"]:
        lines += ["", "### 未命中清单（供人工复核）", ""]
        for m in t1["misses"]:
            lines.append(f"- `{m['id']}` [{m['category']}] {m['question']}"
                         f" → 前几名：{m['top_docs']}")
    return lines


def render_markdown(results: dict, compared: list[str]) -> str:
    """人读报告。刻意把"未测项"放在指标前面 —— 先说清楚哪些数不存在。"""
    suites = _tiers_by_suite(results)
    untested = _untested_lines(suites)
    if not suites:
        # 一个套件都没有 = `--suite` 过滤空了、或注册表出问题。这句话必须由报告说：
        # 少了它，一份只有标题的报告看起来像"跑过了，一切正常"。
        untested.insert(0, "- **本次没有任何套件结果**（`--suite` 筛完了是空的，"
                            "或注册表里读不出套件）—— 这不是通过，是没有数字；"
                            "门禁对此返回 3。")
    lines = [
        f"# 评测报告 {date.today().isoformat()}",
        "",
        "## 未测项（不是 0 分，是没测）",
        "",
        *untested,
    ]

    cross = _cross_suite_lines(results)
    if cross:
        lines += [
            "",
            "## 跨套件汇总（spec §4.5）",
            "",
            "> 这一张表是「两套语料」这件事唯一的交付面：分档正文按套件各写一遍，"
            "没人能从里面看出两套之间的差。表里每一格都必须有内容 —— "
            "空格和 `0` 在 markdown 里长得一样，而它们说的是相反的两件事。",
            "",
            *cross,
        ]
        warnings = leak_warnings(results)
        if warnings:
            # spec §4.4 的折法在这里落地：Tier 1b 的泄漏**进报告、不进退出码**。
            # 报告里没这句话的话，"只警告不判红"就成了"没写"—— 而没人会去翻 stdout。
            lines += ["", "### Tier 1b 泄漏警告（不参与退出码）", ""]
            lines += [f"- ⚠️ {w}" for w in warnings]

    for name, tiers in suites.items():
        lines += [""] + _suite_lines(name, tiers)

    if compared:
        lines += ["", "## 与基线比较", ""] + [f"- {c}" for c in compared]
    return "\n".join(lines) + "\n"


def compare_with_baseline(results: dict, baseline: dict | None) -> list[str]:
    """返回差异说明列表；非空且含退步时由 main() 决定退出码。

    🔴 调用方传进来的是 **`slim_results(results)`，不是 `results`**。
    这不是一句提醒，是这段代码能不能失败的分界线：`metrics.evaluate` 不发
    `recall_at_1`，那个键是 `slim_results` 从 `arms[主臂].recall_by_k["1"]` 提炼出来的。
    拿未瘦身的事实结果来比，下面那个 `for key in (…, "recall_at_1", …)` 的每一轮都会
    在 `current.get(key) is None` 上 continue —— 于是"重排把第一名弄丢了"这种回归
    在这条唯一的自动化路径上是隐形的（实测 rc=0、差异清单为空，而 1540 条用例全绿，
    因为夹具当时凭空给 tier1b 加了一个生产者根本不发的 `recall_at_1`）。
    两侧形状必须同源：**基线是 slim 出来的，比较的也得是 slim 出来的。**

    文案一律以 `"<套件名>.<档>.<指标>"` 开头：不带套件名的"tier1a.recall@1 退步"
    在多套件下无法定位是哪一个套件的，而"哪个套件退步了"正是这句话唯一有用的部分。

    两层遍历而不是"取第一个套件"：只查一处等于给其余套件留了免检通道 ——
    Task 6 的门禁用例（只有第二个套件泄漏）钉的就是同一种形状。
    """
    if baseline is None:
        return ["没有基线文件，本次结果将成为基线（用 --update-baseline 落盘）"]

    problems: list[str] = []
    for suite_name, tiers in _tiers_by_suite(results).items():
        base_suites = baseline.get("suites", {}).get(suite_name)
        if base_suites is None:
            # 新套件第一次跑没有可比的东西。这必须**写出来**：静默 continue 之后
            # 报告里既没有它的数字也没有"为什么没有"，读者只会看到一片空白。
            problems.append(f"{suite_name}：基线里没有这个套件，本次结果将成为它的基线")
            continue
        for tier in METRIC_TIERS:
            current, base = tiers.get(tier), base_suites.get(tier)
            # None = 这一档没跑成（或未测）。未测不参与判定，也**不参与"没有退步"**：
            # 那条区分由退出码 3 和报告的未测清单负责，不是由这里假装通过负责。
            if current is None or base is None:
                continue
            for key in ("recall_at_k", "recall_at_1", "mrr"):
                # recall_at_1 只有 Tier 1b 有（tier1a 那一格 slim 出来就是 None）：
                # `recall@5` 四臂全满分，能退步的只有 @1。
                # 少了它，"重排把第一名弄丢了"这种回归在门禁里是隐形的。
                if current.get(key) is None or base.get(key) is None:
                    continue
                delta = current[key] - base[key]
                if delta < -TOLERANCE:
                    problems.append(
                        f"{suite_name}.{tier}.{key} 退步 {delta:+.4f}"
                        f"（基线 {base[key]:.4f} → 当前 {current[key]:.4f}）"
                    )
            # 泄漏用 .get 而不是下标：skipped 形状的 `retired_leak_count` 是 None，
            # 拿它去比大小会 TypeError —— 而崩在比较这一步等于把整份报告带走。
            leak, base_leak = current.get("retired_leak_count"), base.get("retired_leak_count") or 0
            if leak is not None and leak > base_leak:
                problems.append(
                    f"{suite_name}.{tier}.retired_leak_count 从 {base_leak} 变成 {leak}"
                )
    return problems


def leak_warnings(results: dict) -> list[str]:
    """Tier 1b 各臂的非现行泄漏 —— **警告，不进退出码**。

    spec §4.4 的取舍：Tier 1b 要真 MySQL + 真 Milvus + 嵌入 key。把它压进退出码，
    "外部依赖没跑成"和"废止文档漏了"就共用同一个红色信号，而那是本项目最反对的
    失败形状（分不清"没测"与"测出问题"）。折法是这一句：**报得响亮，但不判红。**

    逐套件、逐臂列，不是只列第一套：`arms` 里 `vector` 臂漏了而主臂没漏，恰恰是
    "时效过滤只在关键词路生效、向量路没生效"的那种形状 —— 只看主臂会当场放过它。
    没跑（None）的档一条都不生成：给"没测"写一句"泄漏 0"会被读成"查过，干净"。

    🔴 括号外面那个总数取的是**各臂的最大值**，不是主臂的计数。以前两者一个看主臂、
    一个遍历四臂，于是漏在 vector 臂而混合臂挡住的那次运行印出来是自相矛盾的一句
    "非现行文档被召回 0 条（臂：vector(3)）" —— 而那正是这一行唯一要报的形状。
    用 max 不用 sum：同一个废止文档在四臂里各召回一次是四次检索、一份错依据，
    sum 会把"一臂漏 3"朗读成"泄漏恶化到 12"，等于把同一条消息按臂数放大音量。
    """
    warnings: list[str] = []
    for name, tiers in _tiers_by_suite(results).items():
        t1b = tiers.get("tier1b")
        if not isinstance(t1b, dict):
            continue
        leaking = {}
        for arm, data in (t1b.get("arms") or {}).items():
            count = data.get("retired_leak_count") if isinstance(data, dict) else None
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                leaking[arm] = count
        top = t1b.get("retired_leak_count")
        candidates = [*leaking.values()] + ([top] if isinstance(top, int) else [])
        total = max(candidates, default=0)
        if total <= 0:
            continue
        arms = "、".join(f"{arm}({n})" for arm, n in sorted(leaking.items())) or "主臂"
        warnings.append(
            f"{name}.tier1b 非现行文档被召回 {total} 条（臂：{arms}）"
            "—— 警告：本档不参与退出码，理由见 spec §4.4"
        )
    return warnings


def evaluate_gate(results: dict, problems: list[str]) -> int:
    """退出码。🔴 每一档都是**遍历套件**，不是取 `suites` 的第一个键。

      1  任一套件的 Tier 1a 泄漏非 0（硬门禁：给了错依据）
      3  任一套件**拿不出泄漏 verdict**，或这次一个套件都没跑
      2  基线比较里有退步
      0  通过

    顺序 1 → 3 → 2：泄漏是"已经给了错依据"（最贵），没数字是"没有结论"，
    退步只是"差了一点"。这套优先级与扁平时代逐字相同；**变宽的是 3 的判据**
    （见下面那段），所以一次"跑成了、但那一档其实没判任何用例"的运行，
    以前是 0、现在是 3。这是有意的收紧，不是顺带：那种 0 从来没有依据。

    🔴 3 的判据是 `_leak_verdict` 而不是"tier1a 是不是 None"。以前只防那一种，
    而它恰好是 `run_all` 唯一产不出来的那种（`run_tier1a` 永远返回 dict）；
    真正会发生的是另外两种 —— `retired_leak_count=None`（`harness._skipped` 的写法）
    和 `samples.graded==0`（新注册一套、用例还没落地）—— 两个都在裸真值判断下
    以 0 号退出码过关，并且让跨套件表那一格写 `0`：一次没发生的检查被交付成
    "查过，干净"。判定与渲染现在共用同一个函数，两边不许各说各话。

    `not suites` 也算 3：`--suite` 过滤、注册表为空、调用方传了 `()` 都会走到这里，
    而"什么都没测"返回 0 等于给一次空跑发绿牌 —— CI 里最难发现的就是这种绿。
    """
    suites = _tiers_by_suite(results)
    verdicts = {name: _leak_verdict(tiers) for name, tiers in suites.items()}
    leaked = [name for name, (count, _) in verdicts.items() if count]
    unmeasured = [name for name, (count, _) in verdicts.items() if count is None]

    if leaked:
        # 刻意用 ASCII：中文 Windows 的控制台是 cp936，emoji 会抛 UnicodeEncodeError ——
        # 那等于让门禁在**它正要报错的时候**自己崩掉，是最坏的一种失败。
        # 点名**全部**泄漏的套件：只报第一个的话，修的人查完一套就以为修完了，
        # 另一套还在漏，而退出码仍然非 0，他会以为自己已经修好了。
        print(f"  [X] 硬门禁失败：非现行文档被召回（套件 {', '.join(leaked)}）")
        return 1
    if unmeasured or not suites:
        # 原因逐套件写出来：三种未测（整档没跑 / 计数不是数 / 空转）的修法完全不同，
        # 只说"没有 Tier 1a 数字"会把人支去查一个本来就跑成了的档。
        reasons = "、".join(
            f"{name}（{verdicts[name][1]}）" for name in unmeasured
        ) or "本次一个套件都没跑"
        print(f"  [X] 别把没测当过了：这些套件拿不出泄漏 verdict —— {reasons}")
        return 3
    if any("退步" in p for p in problems):
        return 2
    return 0


def main(argv: list[str]) -> int:
    update_baseline = "--update-baseline" in argv
    backend = backend_from_argv(argv)
    try:
        suites = suites_from_argv(argv)
    except UnknownSuite as exc:
        print(f"  [X] {exc}")
        return 3

    # 🔴 基线在**跑之前**读，这个顺序有三件事压在上面：
    #
    #   1. `--update-baseline` 是本文件对"基线不合格"给出的**指定**出路（报错消息里
    #      写的就是这一句命令）。它必须真能把文件救回来 —— 而不是先 `return 3`、
    #      把写盘留在后面。让人照着报错敲一遍、拿到同一句报错和一个字节没变的文件，
    #      剩下的唯一出路是手删 `evaluation/baseline.json`：而那正是"旧数字的去留"，
    #      本设计声明它必须是**被人看见的决定**（spec 决策 E），`rm` 不是决定。
    #   2. `run_all` 在 `--mysql` / `--tier1b` 下是真花钱的（建库、灌语料、四臂发
    #      embedding 请求）。放在验基线之前，就是一次"钱烧完了、结论没有、什么也没写"。
    #   3. 不合格时**一个文件都不写**：一份"退步判定没有结论"的报告留在 docs/ 里，
    #      下一班会当成结论读。
    discarded: str | None = None
    # 先声明再赋值：带 `--update-baseline` 时下面那个 except 分支会把基线**丢掉**
    # （重生成），此时 `baseline` 必须是 None 而不是没绑上 —— 否则
    # `compare_with_baseline` 那一行会抛 UnboundLocalError，
    # 又是一个"补救手段自己崩在退出码 1 上"的形状。
    baseline: dict | None = None
    try:
        baseline = load_baseline(BASELINE_FILE)
    except BaselineError as exc:
        # 一个 handler 接两种坏法（`BaselineSchemaMismatch` / `BaselineUnreadable`）：
        # 接的是**类型**而不是消息文本，所以以后再加一种坏法不用回来加 except。
        # 分开两个类不是为了这里分流，是为了消息说得准 —— 而处置本来就该一样：
        # 不带 `--update-baseline` 时说"没有结论"（3）；带着时这正是那条命令的活儿，
        # 覆盖它、并把"旧数字作废"这句话留下来。
        #
        # 为什么不能像改之前那样直接 return 3：未捕获时进程以 **1** 退出，
        # 而 1 在这个工具里的意思是"非现行文档被召回"；一次基线格式过期冒充
        # 一次硬门禁失败，正是本项目最反对的"两种失败共用一个红色信号"。
        # 3 才是这里的真话：退步判定**没有结论**，别把它当成过了。
        if not update_baseline:
            print(f"  [X] {exc}")
            return 3
        discarded = f"旧基线已作废、由本次结果覆盖：{exc}"
        print(f"  [!] {discarded}")

    try:
        results = run_all(
            backend=backend, with_vector_tier=vector_tier_requested(argv), suites=suites
        )
    except harness.EvalBackendError as exc:
        # 后端配错（库名撞业务库 / 评测库没升到 head / 缺 FULLTEXT / 方言不符 / 后端名不认识）
        # 是"该跑的档没跑起来"= 3，不是"给了错依据"= 1。放它冒出去就是未捕获异常，
        # 进程以 1 退出 —— 一次配置问题冒充一次硬门禁失败，正是本文件最反对的
        # "两种失败共用一个红色信号"。消息本身已经是一句能照做的提示，原样印出来。
        #
        # 这不是假想的边角：本仓库每加一条迁移，`migration_head()` 就往前走一格，
        # 而评测库要人手动 `alembic upgrade head` —— 下一次 `--mysql` 就会撞。
        print(f"  [X] {exc}")
        return 3
    by_suite = _tiers_by_suite(results)

    # 🔴 与基线比的是**瘦身后的**结果，见 `compare_with_baseline` 的 docstring：
    # 基线是 `slim_results` 写的，比较的另一侧必须是同一个形状，否则 @1 那一维恒为 None。
    problems = compare_with_baseline(slim_results(results), baseline)
    if discarded is not None:
        # 把"没有基线文件，本次结果将成为基线"换成说得出原因的那一句：
        # 文件是**在**的，只是不合格，而它刚刚被覆盖 —— 这句话要同时进 stdout 和报告，
        # 否则"旧数字是怎么没的"又变回一次没人记录的覆盖。
        problems = [discarded]

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    (RESULTS_DIR / f"{stamp}.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / f"eval-{stamp}.md").write_text(
        render_markdown(results, problems), encoding="utf-8"
    )

    if update_baseline:
        # 写的是 `slim_results(results)`，不是 `results`：完整结果里带着 `engine`、
        # `misses`、`retired_leaks` 这些每次运行都会变的东西，进基线就等于让基线文件
        # 每次都被重写 —— "基线是一个可 diff 的文件"这句话随之作废（diff 不出信息了）。
        BASELINE_FILE.write_text(
            json.dumps(slim_results(results), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"基线已更新 -> {BASELINE_FILE}")

    print(f"报告已写出：docs/eval-{stamp}.md")
    # 把"这次量的是哪条关键词路"逐套件回显一遍：命令行上打了 --mysql 的人
    # 最需要的就是这一行确认它真的生效了（而不是静默用了默认后端）。
    # 逐套件打印而不是只打第一套：两套语料的口径可能不同（比如某一套的 Milvus 没跑成），
    # 混成一行就等于把两个结论拼成一句话。
    for name, tiers in by_suite.items():
        t1 = tiers.get("tier1a")
        for line in _engine_lines((t1 or {}).get("engine")):
            print("  ", f"[{name}]", line.lstrip("- "))
    for line in problems:
        print("  !", line)
    # Tier 1b 的泄漏走这一条，不走退出码（spec §4.4）：
    # 同一句"有东西漏了"在两档里的分量不一样，硬把它们绑成一个信号就会互相污染。
    for warning in leak_warnings(results):
        print("  !", warning)

    return evaluate_gate(results, problems)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
