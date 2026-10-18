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

from evaluation import harness

ROOT = Path(__file__).resolve().parent
BASELINE_FILE = ROOT / "baseline.json"
RESULTS_DIR = ROOT / "results"
DOCS_DIR = ROOT.parent / "docs"

# 容差：recall/MRR 掉超过 2 个百分点算退步。定这么松是因为语料还小（18 条用例），
# 一条用例的抖动就是 5 个百分点 —— 语料扩到百条级别后应该把它收紧到 1 个点。
TOLERANCE = 0.02


def run_all(k: int = 5) -> dict:
    """跑所有**当前能跑的**档，返回 `{tier: 指标}`。

    跑不了的档写 None 而不是 0 —— 报告与门禁都要能区分"没测"和"测了但全错"。
    Tier 1b 直接调 `harness.run_tier1b`：它自己会在缺 key / 缺 Milvus 时返回 `skipped`，
    所以这里不需要再判一遍环境（两处各判一次，迟早一处说能跑一处说不能）。
    Tier 2 仍不在此处跑：它要花钱调模型，必须显式 `--tier2` 才执行。
    """
    t1b = harness.run_tier1b(k=k)
    return {
        "tier1a": harness.run_tier1a(k=k),
        "tier1b": None if t1b.get("skipped") else t1b,
        "tier1b_skipped": t1b.get("skipped"),
        "tier2": None,
    }


def _fmt(value) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def _tier1b_lines(t1b: dict) -> list[str]:
    """四臂并排 —— 重点是把"重排开/关"的差直接算出来给人看。"""
    lines = [
        f"- 语料：{t1b['engine']['vectors_written']} 个向量块，"
        f"嵌入模型 {t1b['engine']['embedding_model']}",
        f"- 关键词路分支：{t1b['engine']['keyword_path']}",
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


def render_markdown(results: dict, compared: list[str]) -> str:
    """人读报告。刻意把"未测项"放在指标前面 —— 先说清楚哪些数不存在。"""
    t1b = results.get("tier1b")
    untested = []
    if t1b is None:
        untested.append(
            "- **Tier 1b**（向量路 / 混合检索 recall、MRR、重排对比）：需要可达的 Milvus"
            f" 与 `EMBEDDING_API_KEY`。本次原因：{results.get('tier1b_skipped') or '未运行'}"
        )
    untested.append(
        "- **Tier 2**（引用正确率、数字可溯源率、拒答准确率、注入劫持率）："
        "判分器与 A/B 已实现，但**没有可报告的数字** —— 首次实测两臂劫持率均为 0%，"
        "基线就没有下探空间（天花板效应），详见 `evaluation/README.md`。"
    )
    lines = [
        f"# 评测报告 {date.today().isoformat()}",
        "",
        "## 未测项（不是 0 分，是没测）",
        "",
        *untested,
        "",
        "## Tier 1a —— 关键词路（SQLite，零外部依赖）",
        "",
    ]
    t1 = results.get("tier1a")
    if t1 is None:
        lines.append("_本档没跑起来。_")
        return "\n".join(lines) + "\n"

    lines += [
        f"- 样本：判命中 {t1['samples']['graded']} 条 / 该拒答 {t1['samples']['refusal']} 条",
        f"- `recall@{t1['k']}` = **{_fmt(t1['recall_at_k'])}**",
        f"- `MRR` = **{_fmt(t1['mrr'])}**",
        f"- 🔴 非现行文档被召回 = **{t1['retired_leak_count']}**（门禁要求恒为 0）",
        "",
        "> **这个 1.0 不代表检索强。** Tier 1a 只跑关键词路（子串匹配），"
        "而标注的证据文本本来就是从语料里抄出来的独特句子，这一档接近满分是预期的。"
        "有意义的数是 MRR 小于 1（排序不完美）和泄漏为 0（门禁真的在挡东西）。",
        "",
        "| 类别 | recall@5 | 样本数 |",
        "| --- | --- | --- |",
    ]
    for cat, v in t1["per_category"].items():
        lines.append(f"| {cat} | {_fmt(v['recall_at_k'])} | {v['n']} |")

    if t1b is not None:
        lines += ["", "## Tier 1b —— 真向量路（Milvus + bge-m3）", ""]
        lines += _tier1b_lines(t1b)

    if t1["misses"]:
        lines += ["", "## 未命中清单（供人工复核）", ""]
        for m in t1["misses"]:
            lines.append(f"- `{m['id']}` [{m['category']}] {m['question']}"
                         f" → 前几名：{m['top_docs']}")

    if compared:
        lines += ["", "## 与基线比较", ""] + [f"- {c}" for c in compared]
    return "\n".join(lines) + "\n"


def compare_with_baseline(results: dict, baseline: dict | None) -> list[str]:
    """返回差异说明列表；非空且含退步时由 main() 决定退出码。"""
    if baseline is None:
        return ["没有基线文件，本次结果将成为基线（用 --update-baseline 落盘）"]

    problems: list[str] = []
    for tier, current in results.items():
        base = baseline.get(tier)
        if current is None or base is None:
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

    results = run_all()
    t1 = results["tier1a"]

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
        # 只收"值是指标字典"的档：`tier1b_skipped` 是一个字符串说明，
        # 混进来会让下面的 `data["recall_at_k"]` 直接 TypeError
        # （实测：`--update-baseline` 一跑就崩，而崩在写基线这一步 = 基线被清空）。
        slim = {
            tier: (None if not isinstance(data, dict) else {
                "recall_at_k": data["recall_at_k"], "mrr": data["mrr"],
                "recall_at_1": (data.get("recall_by_k") or {}).get("1"),
                "retired_leak_count": data["retired_leak_count"],
                "samples": data["samples"],
            })
            for tier, data in results.items()
        }
        BASELINE_FILE.write_text(
            json.dumps(slim, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"基线已更新 -> {BASELINE_FILE}")

    print(f"报告已写出：docs/eval-{stamp}.md")
    for line in problems:
        print("  !", line)

    if t1 is None:
        return 3
    if t1["retired_leak_count"] != 0:
        # 刻意用 ASCII：中文 Windows 的控制台是 cp936，emoji 会抛 UnicodeEncodeError ——
        # 那等于让门禁在**它正要报错的时候**自己崩掉，是最坏的一种失败。
        print("  [X] 硬门禁失败：非现行文档被召回")
        return 1
    if any("退步" in p for p in problems):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
