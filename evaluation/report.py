"""评测报告：跑各档指标 → 写 json 与 md → 与基线比较 → 用退出码说话。

退出码是这个小工具的全部意义：
  0  达标
  1  🔴 硬门禁失败（非现行文档被召回）—— 不是"质量差"，是"给了错依据"
  2  指标相对基线退步超过容差
  3  该跑的档没跑起来（依赖缺失），报告里会是 null —— 别把"没测"当"过了"

为什么基线要提交进仓库：没有它，"recall 从 0.94 掉到 0.88" 这句话没人说得出口，
只能靠印象。基线是一个可 diff 的文件，退步就是一次可指认的变更。
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

from evaluation import dataset, harness

ROOT = Path(__file__).resolve().parent
BASELINE_FILE = ROOT / "baseline.json"
RESULTS_DIR = ROOT / "results"
DOCS_DIR = ROOT.parent / "docs"

# 容差：recall/MRR 掉超过 2 个百分点算退步。定这么松是因为语料还小（18 条用例），
# 一条用例的抖动就是 5 个百分点 —— 语料扩到百条级别后应该把它收紧到 1 个点。
TOLERANCE = 0.02

# 基线里存的**档**。`results` 里还有 `backend`、`tier1b_skipped` 这类运行说明，
# 它们是字符串，不是指标 —— 按这个名单收，比按"isinstance 一下"收更不容易漏。
METRIC_TIERS = ("tier1a", "tier1b", "tier2")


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
    names = tuple(suites) if suites is not None else tuple(dataset.SUITES)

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
    """四臂并排 —— 重点是把"重排开/关"的差直接算出来给人看。"""
    lines = [
        *_engine_lines(t1b.get("engine")),
        "",
        "| 臂 | recall@1 | recall@3 | recall@5 | MRR | 非现行泄漏 | 重排实跑 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, arm in t1b["arms"].items():
        by_k = arm.get("recall_by_k", {})
        lines.append(
            f"| {name} | {_fmt(by_k.get('1'))} | {_fmt(by_k.get('3'))} "
            f"| {_fmt(by_k.get('5'))} | {_fmt(arm['mrr'])} "
            f"| {arm['retired_leak_count']} | {'是' if arm['rerank_actually_ran'] else '否'} |"
        )
    base = t1b["arms"].get("hybrid")
    top = t1b["arms"].get("hybrid+rerank")
    if base and top and base["recall_by_k"].get("1") is not None:
        gain = top["recall_by_k"]["1"] - base["recall_by_k"]["1"]
        lines += [
            "",
            f"> 重排带来的 `recall@1` 变化：**{gain:+.4f}**"
            f"（{_fmt(base['recall_by_k']['1'])} → {_fmt(top['recall_by_k']['1'])}）。"
            "`recall@5` 四臂都是满分，所以这个数是唯一有鉴别力的那一个。",
        ]
    return lines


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
        lines += ["", "### Tier 1b —— 真向量路（Milvus + bge-m3）", ""]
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
    lines = [
        f"# 评测报告 {date.today().isoformat()}",
        "",
        "## 未测项（不是 0 分，是没测）",
        "",
        *_untested_lines(suites),
    ]
    for name, tiers in suites.items():
        lines += [""] + _suite_lines(name, tiers)

    if compared:
        lines += ["", "## 与基线比较", ""] + [f"- {c}" for c in compared]
    return "\n".join(lines) + "\n"


def compare_with_baseline(results: dict, baseline: dict | None) -> list[str]:
    """返回差异说明列表；非空且含退步时由 main() 决定退出码。"""
    if baseline is None:
        return ["没有基线文件，本次结果将成为基线（用 --update-baseline 落盘）"]

    # ⏳ 临时分支，Task 5 的 schema 2 一到就删。
    # 结果形状在 Task 4 换了（档位进了 `suites[套件名]`），而基线文件还是扁平的。
    # 这里必须**显式说**比较没做：让下面的遍历静默比不出任何差异，报告就会以
    # "没有差异"的样子交付一份根本没做过的核对 —— 那是本报告最不能接受的一种绿。
    if "suites" in results and "suites" not in baseline:
        return ["基线比较未生效：结果已按套件分层，基线还是扁平结构（schema 2 由 Task 5 落地）"]

    problems: list[str] = []
    for tiers in _tiers_by_suite(results).values():
        for tier, current in tiers.items():
            base = baseline.get(tier)
            # `backend` 是一个字符串（"sqlite"/"mysql"），不是指标字典 —— 不能进来比
            if current is None or base is None or not isinstance(current, dict):
                continue
            for key in ("recall_at_k", "recall_at_1", "mrr"):
                # recall_at_1 只有 Tier 1b 有：`recall@5` 四臂全满分，能退步的只有 @1。
                # 少了它，"重排把第一名弄丢了"这种回归在门禁里是隐形的。
                if current.get(key) is None or base.get(key) is None:
                    continue
                delta = current[key] - base[key]
                if delta < -TOLERANCE:
                    problems.append(
                        f"{tier}.{key} 退步 {delta:+.4f}（基线 {base[key]:.4f} → 当前 {current[key]:.4f}）"
                    )
            if current["retired_leak_count"] > base.get("retired_leak_count", 0):
                problems.append(
                    f"{tier}.retired_leak_count 从 {base.get('retired_leak_count', 0)} "
                    f"变成 {current['retired_leak_count']}"
                )
    return problems


def main(argv: list[str]) -> int:
    update_baseline = "--update-baseline" in argv
    backend = backend_from_argv(argv)

    results = run_all(backend=backend, with_vector_tier=vector_tier_requested(argv))
    suites = _tiers_by_suite(results)

    baseline = None
    if BASELINE_FILE.exists():
        baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    problems = compare_with_baseline(results, baseline)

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
        # ⏳ Task 5 的 `slim_results` 一到就换成它。这里宁可拒绝写文件：
        # 旧写法是 `{tier: _slim_metrics(results.get(tier))}`，而档位现在住在套件里面，
        # `results.get("tier1a")` 恒为 None —— 于是"更新基线"会写出一份三档全 null 的
        # 文件，下一次比较全部比对不到基线，报告看起来像"第一次跑"。
        # 基线被清空比基线过期更坏，因为它让退步门禁静默失效。
        raise SystemExit(
            "基线写入暂未接通：结果已按套件分层，schema 2 的写法在 Task 5 落地。"
            "本次不写基线文件（旧写法会把基线写成全 null）。"
        )

    print(f"报告已写出：docs/eval-{stamp}.md")
    # 把"这次量的是哪条关键词路"逐套件回显一遍：命令行上打了 --mysql 的人
    # 最需要的就是这一行确认它真的生效了（而不是静默用了默认后端）。
    # 逐套件打印而不是只打第一套：两套语料的口径可能不同（比如某一套的 Milvus 没跑成），
    # 混成一行就等于把两个结论拼成一句话。
    for name, tiers in suites.items():
        t1 = tiers.get("tier1a")
        for line in _engine_lines((t1 or {}).get("engine")):
            print("  ", f"[{name}]", line.lstrip("- "))
    for line in problems:
        print("  !", line)

    # 门禁：逐套件判定，不看"第一个套件"。
    # 🔴 只查 `next(iter(suites))` 的实现能在只有一个套件的今天全绿，
    # 而 Task 9 之后新套件泄漏照样报 0 —— 所以这三条都是遍历，不是取值。
    # 顺序 1 → 3 → 2：泄漏是"已经给了错依据"（最贵），没跑起来是"没有结论"，
    # 退步只是"数字变差了一点"。单套件时与旧顺序逐字等价。
    missing = [name for name, tiers in suites.items() if tiers.get("tier1a") is None]
    leaked = [name for name, tiers in suites.items()
              if (tiers.get("tier1a") or {}).get("retired_leak_count")]
    if leaked:
        # 刻意用 ASCII：中文 Windows 的控制台是 cp936，emoji 会抛 UnicodeEncodeError ——
        # 那等于让门禁在**它正要报错的时候**自己崩掉，是最坏的一种失败。
        print(f"  [X] 硬门禁失败：非现行文档被召回（套件 {', '.join(leaked)}）")
        return 1
    if missing:
        print(f"  [X] 这些套件没有 Tier 1a 数字，别把没测当过了：{', '.join(missing)}")
        return 3
    if any("退步" in p for p in problems):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
