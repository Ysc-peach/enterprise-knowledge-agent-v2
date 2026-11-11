"""评测语料与用例集的读取、文本归一。

`normalize` 放在这里而不是 metrics 里，是因为 Tier 0 的"标注还在不在语料里"和
Tier 1 的"召回有没有命中"**必须用同一个归一规则** —— 两边各写一份，迟早出现
"守卫说在、判定说不在"，那种矛盾看起来像语料坏了，实际只是两处实现不一致。
"""

import json
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent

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


class UnknownSuite(LookupError):
    """套件名不认识。用独立异常类型而不是裸 KeyError：
    KeyError 的 str() 自带引号，"可用套件"列表会被塞进一对引号里，读起来像数据坏了。
    """


@dataclass(frozen=True, eq=False)
class Suite:
    """一份语料 + 一套用例 + 它需要的资源名。

    `eq=False` 是刻意的：`superseded_by` / `retired` 是 dict，frozen dataclass 默认
    会生成"按字段取哈希"的 __hash__，而 dict 不可哈希 —— 一旦有人把 Suite 放进
    set 或当 dict 键，报错的是运行时而不是定义时。注册表是单例，按身份相等足够。

    六个读方法直接写在这个类体里。**不要**做成 mixin 再 `dataclass(...)` 套一层 ——
    那种写法会让字段定义丢失（`dataclass` 只处理它直接装饰的那个类体），
    得到一个没有字段的空 dataclass，而且报错点在导入时而不是使用时，很难查。
    """

    name: str
    corpus_dir: Path
    cases_file: Path
    milvus_collection: str
    superseded_by: dict          # Task 2 真正用上；本任务先给 policy 填现有值
    retired: dict                # 同上
    required_categories: frozenset

    def corpus_files(self) -> tuple[Path, ...]:
        return _corpus_files_cached(str(self.corpus_dir))

    def corpus_names(self) -> frozenset[str]:
        return frozenset(p.stem for p in self.corpus_files())

    def corpus_text(self, name: str) -> str:
        return _corpus_text_cached(str(self.corpus_dir), name)

    def normalized_corpus(self, name: str) -> str:
        return _normalized_corpus_cached(str(self.corpus_dir), name)

    def cases(self) -> tuple[dict, ...]:
        return _cases_cached(str(self.cases_file))

    def case_ids(self) -> list[str]:
        return [c["id"] for c in self.cases()]


# 缓存按目录字符串下键，不挂在方法上：方法上的 lru_cache 会把 self 也纳入键，
# 而 self 的哈希正是上面解释过不能用的那个。
@lru_cache(maxsize=None)
def _corpus_files_cached(dir_str: str) -> tuple[Path, ...]:
    return tuple(sorted(Path(dir_str).glob("*.md")))


@lru_cache(maxsize=None)
def _corpus_text_cached(dir_str: str, name: str) -> str:
    for path in _corpus_files_cached(dir_str):
        if name in (path.stem, path.name):
            return path.read_text(encoding="utf-8")
    raise KeyError(f"套件语料里没有这份文件：{name!r}")


def _cases_cached(cases_path: str) -> tuple[dict, ...]:
    """逐行读用例文件。**刻意不加 lru_cache**：原实现的注释写明"测试里要能改完立刻
    看到"，而 Task 13/15 正是在同一个 tmp 路径上反复改写用例文件 —— 加了缓存会让它们
    读到上一轮的内容，表现为"改了标注没生效"。语料文本那三个函数继续缓存，
    因为语料在一次运行里不改。
    """
    rows = []
    for line in Path(cases_path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(json.loads(line))
    return tuple(rows)


@lru_cache(maxsize=None)
def _normalized_corpus_cached(dir_str: str, name: str) -> str:
    return normalize(_corpus_text_cached(dir_str, name))


# ==================== 注册表 ====================

from datetime import datetime

SUITES: dict[str, Suite] = {
    "policy": Suite(
        name="policy",
        corpus_dir=ROOT / "corpus",
        cases_file=ROOT / "cases.jsonl",
        milvus_collection="document_chunks_eval",
        # Task 2 会把 harness 里那两份常量搬到这里；先原样搬过来避免两次改动
        superseded_by={
            "travel-expense-2023": "travel-expense-2024",
            "procurement-2022": "procurement",
            "incident-oncall-2022": "incident-oncall",
            "visitor-access-2023": "visitor-access",
        },
        retired={
            "gift-card-retired": datetime(2025, 12, 31),
            "remote-work-pilot": datetime(2023, 12, 31),
            "periodical-subscription": datetime(2025, 6, 30),
        },
        required_categories=frozenset({
            "policy_fact", "policy_boundary", "term_lookup",
            "no_answer", "injection", "conflict", "freshness",
        }),
    ),
}


def suite(name: str) -> Suite:
    """按名取套件。**没有默认值** —— 见 spec 决策 D。"""
    found = SUITES.get(name)
    if found is None:
        raise UnknownSuite(
            f"没有名为 {name!r} 的评测套件；可用套件：{sorted(SUITES)}"
        )
    return found
