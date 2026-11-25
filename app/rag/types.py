"""检索结果的形状 —— **全项目唯一一份定义**。

## 为什么要有这个文件

一条引用要经过三个地方：生产者（`vector_service._hydrate` 走检索路、
`agent.tools.get_document` 走"取整篇文档"路）、加工者（重排写回分数、融合写回
`retrieval_path`）、消费者（`rag.prompt.build_sources` → `SourceItem` → 前端）。

以前这三处**各自用字面量 dict 声明同一批键**，于是加一个字段要改 8 个文件，
而且漏改不会有任何东西变红 —— 这不是假想：`transcribed` 上线时 `_hydrate` 带了、
`get_document` 没带，结果是"Agent 取扫描件全文"这条路上，模型读出来的内容
冒充文档自带文本层，**静默降级**。

## 这个类型解决什么、不解决什么

解决：**新增键必须先在 `RetrievedChunk` 里出现**，否则 `tests/test_retrieval_types.py`
里那条"生产者发出的键必须是本类型声明键的子集"会红。漂移从"没人发现"变成"当场红"。

不解决：运行时它仍然是普通 dict（`TypedDict` 是纯标注，零行为变更、零性能成本）。
所以它挡的是"忘了同步"，挡不住"逻辑写错" —— 后者仍然归测试管。

`total=False`：两条生产者本来就不发同一批键（检索路有 `retrieval_path`，
文档任务路有 `is_current` / `superseded_by_name`）。刻意不强行统一 ——
那会让文档任务路去填一个假的 `retrieval_path`，**假数据比缺字段更糟**。
"""

from typing import TypedDict


class RetrievedChunk(TypedDict, total=False):
    """一条检索/取文档命中的结果。所有键可选，见各条说明。"""

    # —— 定位 ——
    chunk_id: int
    document_id: int
    document_name: str
    knowledge_base_id: int
    page_number: int | None
    # V2.1 结构感知章节路径与父块上下文（旧数据为 None）
    section_path: str | None
    parent_id: int | None
    parent_content: str | None

    # —— 正文 ——
    content: str

    # —— 相关性 ——
    # 文档级命中（取整篇）刻意是 None：没有"相似度"这个概念，编一个 1.0 会被
    # 前端显示成"相似度 100%"，那是假精度。
    score: float | None
    # 重排前的向量余弦，仅在启用重排时有值 —— 留着是为了能直接看出
    # "重排把谁提到了前面"。
    vector_score: float | None
    # 召回来源：vector / keyword / both。文档级命中没有这个键。
    retrieval_path: str

    # —— 内容来源（可信度）——
    # True = 这段文字由视觉模型从扫描页转录，不是文档自带的文本层。
    # 漏标一次，"答案可溯源到原文"这句话在那条路上就不成立了。
    transcribed: bool

    # —— 时效凭证 ——
    # 答案要能写出"依据《X》2024修订 · 生效 2024-03-01"
    effective_date: object
    version_tag: str | None
    # 仅文档任务路：点名的旧版照样给，但必须带标记（渲染见 prompt.build_context）
    is_current: bool
    superseded_by_name: str | None
