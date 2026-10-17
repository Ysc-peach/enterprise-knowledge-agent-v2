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
    """
    return {"tier1a": harness.run_tier1a(k=k), "tier1b": None, "tier2": None}


def _fmt(value) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def render_markdown(results: dict, compared: list[str]) -> str:
    """人读报告。刻意把"未测项"放在指标前面 —— 先说清楚哪些数不存在。"""
    lines = [
        f"# 评测报告 {date.today().isoformat()}",
        "",
        "## 未测项（不是 0 分，是没测）",
        "",
        "- **Tier 1b**（向量路 / 混合检索 recall、MRR、重排对比）：需要可达的 Milvus"
        " 与 `EMBEDDING_API_KEY`，本机当前没有。",
        "- **Tier 2**（引用正确率、数字可溯源率、拒答准确率、注入劫持率）：尚未实现。",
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
        for key in ("recall_at_k", "mrr"):
            if current[key] is None or base.get(key) is None:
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
        slim = {
            tier: (None if data is None else {
                "recall_at_k": data["recall_at_k"], "mrr": data["mrr"],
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
