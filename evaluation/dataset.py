"""评测语料与用例集的读取、文本归一。

`normalize` 放在这里而不是 metrics 里，是因为 Tier 0 的"标注还在不在语料里"和
Tier 1 的"召回有没有命中"**必须用同一个归一规则** —— 两边各写一份，迟早出现
"守卫说在、判定说不在"，那种矛盾看起来像语料坏了，实际只是两处实现不一致。
"""

import json
import unicodedata
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CORPUS_DIR = ROOT / "corpus"
CASES_FILE = ROOT / "cases.jsonl"

# 归一时丢掉的字符：空白 + 中英标点。
# **刻意不丢数字与字母** —— 时效正确性和幻觉检测全靠数字（额度、时限、条款号），
# 把它们归一掉就等于放弃最要紧的那部分信号。
_DROP = set(
    " \t\n\r　，。、；：！？“”‘’（）《》【】「」『』—…·"
    ",.!?:;'\"()<>[]{}|-_/\\*&%$#@~`^+=<"
)


def normalize(text: str) -> str:
    """NFKC 归一 + 小写 + 去标点空白。

    为什么非要归一：标注里的 quote 是人工抄的，多一个空格、全角半角混用、
    掉了个标点，都会让"这句话在语料里"判成"不在" —— 于是评测集报出一堆
    假失效。归一之后两边比较的是内容而不是排版。
    """
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", text or "").lower()
        if ch not in _DROP
    )


@lru_cache(maxsize=None)
def corpus_files() -> tuple[Path, ...]:
    return tuple(sorted(CORPUS_DIR.glob("*.md")))


@lru_cache(maxsize=None)
def corpus_names() -> frozenset[str]:
    return frozenset(p.stem for p in corpus_files())


@lru_cache(maxsize=None)
def corpus_text(name: str) -> str:
    """按文件名（带不带 .md 都行）读语料正文。读不到就 KeyError，不静默返回空串。"""
    for path in corpus_files():
        if name in (path.stem, path.name):
            return path.read_text(encoding="utf-8")
    raise KeyError(f"评测语料里没有这份文件：{name!r}（现有 {sorted(corpus_names())}）")


@lru_cache(maxsize=None)
def normalized_corpus(name: str) -> str:
    return normalize(corpus_text(name))


def cases() -> tuple[dict, ...]:
    """逐行读 cases.jsonl。不缓存 —— 测试里要能改完立刻看到。"""
    rows = []
    for line in CASES_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(json.loads(line))
    return tuple(rows)


def case_ids() -> list[str]:
    return [c["id"] for c in cases()]
