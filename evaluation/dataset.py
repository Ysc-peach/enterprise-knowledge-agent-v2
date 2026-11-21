"""评测语料与用例集的读取、文本归一，外加套件注册表。

注册表是**唯一来源**：语料目录、用例文件、时效设定（`superseded_by` / `retired`
和由它们派生的 `non_current_docs`）与 Milvus 集合名（`milvus_collection`）都只写在
这里，共享模块（`harness.py`）不再持有其中任何一份副本 —— 两处各写一次，迟早出现
"改了注册表没改 harness"那种只稀释门禁、不让任何测试变红的分叉。（Task 3 起
`milvus_collection` 有了生产读者，`harness.EVAL_COLLECTION` 常量已删；
`required_categories` 的读者也到位了 —— Tier 0 的类别守卫直接吃
`suite(...).required_categories`，模块级 `REQUIRED_CATEGORIES` 老副本连同
那条过渡期漂移守卫一起删掉了。）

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
    superseded_by: dict          # 唯一来源：ingest 打标记与 non_current_docs 都读它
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

    @property
    def non_current_docs(self) -> frozenset[str]:
        """废止 = 被取代 ∪ 已到期。带 `.md` 是因为检索结果里的 document_name 带扩展名，
        两边字符串对不上时泄漏计数会静默恒为 0（那种 0 比非 0 危险得多）。

        这是**派生属性**，不是第七个读方法：它不读语料目录、只组合上面那两个 dict，
        所以没进 `tests/test_eval_suites.py` 那份转发壳清单 —— 清单收的是"读语料/读用例"
        那一类，把它们做成模块级函数才会恢复隐式默认套件。
        """
        return frozenset(
            f"{n}.md" for n in list(self.superseded_by) + list(self.retired)
        )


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

# 每个套件自带一份时效设定（`superseded_by` / `retired`），它就是 freshness / no_answer
# 类用例的"地面 truth"：没有它，语料里那份 2023 版和礼品卡规则就只是两份普通文档，
# 泄漏与拒答根本无从判定。
# 🔴 扩容时泄漏门禁的材料必须跟着变多：非法文档数量不随语料放大，检出概率就会被稀释
# （"库大了 4 倍而非法文档还是那 4 份"），于是 recall 在掉、泄漏那条却永远绿着，
# 数字假好看。这条理由原先写在 `evaluation/harness.py` 的模块常量上方，
# Task 2 把它随数据一起搬到这里 —— 因为理由离开数据就没人读了。
SUITES: dict[str, Suite] = {
    "policy": Suite(
        name="policy",
        corpus_dir=ROOT / "corpus",
        cases_file=ROOT / "cases.jsonl",
        # 评测专用的 Milvus 集合名（Task 3 起这就是集合名的**唯一来源**，
        # `harness.EVAL_COLLECTION` 已删）。**不能**用生产那个：评测的 chunk_id 是
        # 评测库自己发的、从 1 开始，而生产集合里 id=1 属于某份真实文档 —— `upsert`
        # 按主键覆盖，同名就等于"跑一次评测悄悄改掉一批生产向量"。换名比"小心点"便宜，
        # 也测得住。加套件时必须同时给一个不重复的名字：两个套件共用一个集合，
        # 上一套件的向量就成了下一套件的孤儿（`harness.reset_eval_collection` 的
        # docstring 记着这个事故），`test_collection_names_are_distinct_across_suites`
        # 会让重复直接变红。
        milvus_collection="document_chunks_eval",
        # 语料扩容时下面这两份是**跟着加的**（4 对取代 + 3 份废止），不是抄来的快照。
        # `harness.ingest` 打标记读它们，`Suite.non_current_docs` 由它们算出泄漏门禁的
        # 材料 —— 不要再在外面留一份副本：Task 1 为过渡期留的两条漂移守卫，正是因为
        # 那时读取方还在 `harness` 那侧；读取方换到这里之后它们已随之删掉。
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
    # 第二套语料（Task 9 注册，Ruling 20：注册即落地 16 条**真**用例，不留空文件）。
    # 空 `cases_mfg.jsonl` 会让 `run_all` 的默认"全部套件"循环当场撞上 Task 4/7 修好的
    # 空转门禁（graded==0 或 verdict None → 退出码 3）——那是正确行为，但意味着
    # "只注册、不供用例"的提交方式根本不可能绿。所以这一条与用例文件同一次落地。
    #
    # 时效名单的**名字以 task-8-fix-report §1 为准**，不是计划书 Task 9 里写的那两个
    # （`hazmat-handling-old` / `tooling-register-v1` 从未落地，Ruling 12：
    # 语料是 25 份 / 139 块的既有事实，改数字不改语料 —— 139 里含 Task 10 加注入探针
    # 长出来的那 2 块，Task 8 收尾时是 137）。`test_every_non_current_document_actually_exists_in_the_corpus`
    # 会当场红给一个不存在的名字——这条守卫就是为这一步准备的：名单里每一个名字
    # 都在 `corpus_mfg/` 里、正文完整可读，泄漏门禁量的才是真东西。
    # 5 对取代 + 1 份到期废止 = 6 份非现行文档，与 policy 的 7 份同量级，
    # 稀释问题（`dataset.py` 上方 🔴 注释）在这一套上同样成立。
    "manufacturing": Suite(
        name="manufacturing",
        corpus_dir=ROOT / "corpus_mfg",
        cases_file=ROOT / "cases_mfg.jsonl",
        # 必须与 policy 的 `document_chunks_eval` 不同名（前缀同、名字异）：
        # 共集合 = 上一套件的向量变这一套件的孤儿，还撞 Task 3 的
        # `test_collection_names_are_distinct_across_suites`。
        milvus_collection="document_chunks_eval_mfg",
        superseded_by={
            "cnc-turning-revB": "cnc-turning-revC",
            "heat-treatment-tempering-revA": "heat-treatment-tempering",
            "iqc-inspection-2023": "iqc-inspection",
            "welding-sop-aluminum-v1": "welding-sop-aluminum",
            "injection-process-350-revB": "injection-process-350",
        },
        retired={
            # hazmat-2023 是**到期废止**（物料撤销后未另立承接文本），
            # 没有一对一的 successor，进不了 superseded_by——口径同 policy 的三份 retired。
            "hazmat-handling-2023": datetime(2026, 6, 2),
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
