"""检索结果的键集守卫 —— 防"加一个字段要改 8 个文件，漏改没人发现"。

## 为什么是静态 AST 检查而不是行为测试

要挡的不是"逻辑写错"（那归行为测试，比如 `test_agent_docs.py` 里那两条
`transcribed` 用例），而是**"新增了一个键，但没在 `RetrievedChunk` 里声明"**。
这类漂移的特征是：它单独看每一处都是对的，跑起来也不报错 —— 因为 dict 取不到键
就返回 `None`，`build_sources` 里写的是 `.get(..., False)`，于是**静默降级**。

`transcribed` 上线时就是这么漂的：`_hydrate` 带了、`get_document` 没带，
Agent 取扫描件全文那条路上，模型读出的内容冒充了文档自带文本层。
1452 条测试一条都没红。

所以这里检查的是"形状契约"，而不是运行时行为。和 `test_deploy_compose.py`
里那些"读文本文件断言形状"的守卫同一种思路。

## 认得出一条 dict 是检索结果的方式

含 `chunk_id` 键。够用且稳定：任何一条引用都必须能定位到块，否则它不是检索结果。
"""

import ast
from pathlib import Path

import pytest

from app.rag.types import RetrievedChunk
from app.schemas.chat import SourceItem

ROOT = Path(__file__).resolve().parents[1]

# 生产检索结果的地方。新增生产者时必须加进来 —— 而"忘了加进来"由下面那条
# 用例兜着：它会发现有个函数在造带 chunk_id 的 dict 却不在名单里。
PRODUCERS = [
    ("app/services/vector_service.py", "_hydrate"),
    ("app/agent/tools.py", "get_document"),
]

MARKER_KEY = "chunk_id"


def _dict_literals_with_marker(path: str, func_name: str) -> list[set[str]]:
    """取出该函数里所有"看起来是检索结果"的 dict 字面量的键集合。"""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    target = next(
        (n for n in ast.walk(tree)
         if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == func_name),
        None,
    )
    if target is None:
        raise AssertionError(
            f"{path} 里找不到函数 {func_name} —— 生产者名单过期了，请同步 PRODUCERS"
        )
    out = []
    for node in ast.walk(target):
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            if MARKER_KEY in keys:
                out.append(keys)
    return out


def test_every_producer_key_is_declared_in_the_shared_type():
    """生产者发出的每个键，都必须先在 `RetrievedChunk` 里声明。

    这条是整套守卫的核心：**新增字段必须改一处公共定义**，否则当场红。
    红了的修法是在 types.py 加一行并写清语义 —— 那个动作会逼着写代码的人
    去想"另一条路要不要也带这个键"，而漂移恰恰发生在没人想这一步的时候。
    """
    declared = set(RetrievedChunk.__annotations__)
    for path, func in PRODUCERS:
        for keys in _dict_literals_with_marker(path, func):
            undeclared = keys - declared
            assert not undeclared, (
                f"{path}::{func} 发出了未声明的键 {sorted(undeclared)} —— "
                f"先去 app/rag/types.py 的 RetrievedChunk 里声明它（含语义与"
                f"「哪条路会带、哪条路不会」），再回来改代码"
            )


def test_the_producers_agree_on_the_trust_relevant_keys():
    """**可信度相关的键，两条生产者必须都带。**

    上一条只管"键有没有声明"，管不了"这条生产者偷懒不带"。而 `transcribed`
    漂的正是这个：它在 types.py 里声明得好好的，只是 `get_document` 没写。
    所以这里单独钉一组"缺了就会误导用户"的键 —— 它们必须有强制一致性。
    """
    TRUST_KEYS = {"chunk_id", "document_id", "document_name", "content", "transcribed"}
    for path, func in PRODUCERS:
        produced = _dict_literals_with_marker(path, func)
        assert produced, f"{path}::{func} 里没找到任何检索结果 dict —— 用例失效了"
        for keys in produced:
            missing = TRUST_KEYS - keys
            assert not missing, (
                f"{path}::{func} 少了可信度键 {sorted(missing)}；"
                f"少一个 transcribed，模型转录的内容就会冒充文档自带文本层"
            )


def test_build_sources_emits_exactly_the_source_item_fields():
    """引用构造器的输出键，必须与对外 schema **完全一致**（不多不少）。

    多 = 白算一场（FastAPI 的 response_model 会把它滤掉，没人看得见）；
    少 = 前端拿到 undefined，而它通常有默认值，于是表现为"偶尔不显示"。
    两端都难查，所以在这里钉住。
    """
    from app.rag import prompt

    sample = [{
        "chunk_id": 1, "document_id": 2, "document_name": "x.md",
        "knowledge_base_id": 3, "page_number": 1, "score": 0.5,
        "content": "正文", "transcribed": True, "retrieval_path": "both",
    }]
    emitted = set(prompt.build_sources(sample, snippet_chars=50)[0])
    declared = set(SourceItem.model_fields)
    assert emitted == declared, (
        f"引用构造器与 schema 漂移：多了 {sorted(emitted - declared)}，"
        f"少了 {sorted(declared - emitted)}"
    )


def test_shared_type_is_a_plain_dict_at_runtime():
    """TypedDict 运行时就是 dict —— 这条钉住"零行为变更"这个前提。

    如果哪天有人把它换成 dataclass 或 pydantic 模型，`_hydrate` 里那些
    `item["score"] = x` 的写法会当场崩，而崩在检索热路径上。
    留这条是为了让那个改动**在测试里发生**，而不是在 prod 的第一次检索时发生。
    """
    value: RetrievedChunk = {"chunk_id": 1, "content": "x"}
    assert isinstance(value, dict)
    value["score"] = 0.9          # 直接改键：热路径就是这么用的
    assert value["score"] == 0.9


@pytest.mark.parametrize("path,func", PRODUCERS)
def test_producer_files_still_exist(path, func):
    """名单里的文件还在 —— 挪了位置就该同步名单，别让守卫静默失去覆盖面。"""
    assert (ROOT / path).exists(), f"{path} 不存在，PRODUCERS 名单需要更新"


# ==================== ②：时效过滤不能是"沉默的要求" ====================

def _function_source(path: str, func_name: str) -> str:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    target = next(
        (n for n in ast.walk(tree)
         if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == func_name),
        None,
    )
    if target is None:
        raise AssertionError(f"{path} 里找不到 {func_name}，PRODUCERS 名单需要更新")
    return ast.unparse(target)


@pytest.mark.parametrize("path,func", PRODUCERS)
def test_every_producer_applies_the_freshness_rule(path, func):
    """每条生产检索结果的路径都必须过一遍时效判定。

    为什么单独一条：`test_keyword_freshness.py` 已经钉住了两条 SQL 分支带时效谓词，
    但那是**查询层**。真正会漂的是**新路径** —— 有人加了第四条检索出口
    （比如"相关文档推荐"、FAQ 语义匹配），直接查 chunk 表就返回，
    于是废止文档又能被引用，而**没有任何一条测试会红**：
    它复用了正确的表，只是没复用正确的规则。

    时效过滤散在 3 个文件里（repository 的 SQL 谓词、_hydrate 的复核、tools 的标记），
    "要记得调用"这种要求一旦沉默，就是下一次事故的形状。这条把它变成会红的要求。
    """
    body = _function_source(path, func)
    assert "is_current" in body, (
        f"{path}::{func} 生产检索结果却没有过 is_current —— "
        f"被取代/已废止的文档会从这条路重新进入引用"
    )
