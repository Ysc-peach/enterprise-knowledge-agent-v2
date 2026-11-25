"""Agent 工具注册表（ToolRegistry）。

将 Agent 可调用的工具抽象为带名称、说明、Pydantic 入参模型与执行回调的统一注册表：
  - 内置注册 `search_knowledge`、`get_document`、`list_documents` 三件核心取数工具；
  - 未来扩展企业只读业务工具（如工单查询、假期余额、ERP 状态）只需 `register()` 一条，
    所有工具均受 `db` + `user` 上下文权限边界约束。
"""

from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent import tools
from app.models.user import User


class SearchKnowledgeArgs(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    kb_ids: list[int] | None = None
    top_k: int | None = None


class GetDocumentArgs(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    kb_ids: list[int] | None = None


class ListDocumentsArgs(BaseModel):
    kb_ids: list[int] | None = None


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    args_schema: type[BaseModel]
    handler: Callable[..., dict[str, Any]]


class ToolRegistry:
    """可插拔 Agent 工具注册表。"""

    def __init__(self) -> None:
        self._tools: dict[str, AgentTool] = {}

    def register(self, tool: AgentTool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def list_tools(self) -> list[AgentTool]:
        return list(self._tools.values())

    def invoke(self, tool_name: str, db: Session, user: User, /, **kwargs: Any) -> dict[str, Any]:
        tool = self._tools.get(tool_name)
        if tool is None:
            raise KeyError(f"未注册的 Agent 工具：{tool_name}")
        return tool.handler(db, user, **kwargs)


def _call_search(db: Session, user: User, *, query: str, kb_ids=None, top_k=None) -> dict:
    # 动态查 tools.search_knowledge：兼容单测对 tools 模块属性的 monkeypatch
    return tools.search_knowledge(db, user, query, kb_ids=kb_ids, top_k=top_k)


def _call_get_document(db: Session, user: User, *, name: str, kb_ids=None) -> dict:
    return tools.get_document(db, user, name, kb_ids=kb_ids)


def _call_list_documents(db: Session, user: User, *, kb_ids=None) -> dict:
    return tools.list_documents(db, user, kb_ids=kb_ids)


def _build_default_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(
        AgentTool(
            name="search_knowledge",
            description="在用户有权访问的知识库内执行混合检索（向量+关键词+重排）",
            args_schema=SearchKnowledgeArgs,
            handler=_call_search,
        )
    )
    reg.register(
        AgentTool(
            name="get_document",
            description="按文档关键词精准匹配并获取整篇现行或指定版本的文档全文",
            args_schema=GetDocumentArgs,
            handler=_call_get_document,
        )
    )
    reg.register(
        AgentTool(
            name="list_documents",
            description="列出当前用户可见范围内的全部已完成文档目录与时效标记",
            args_schema=ListDocumentsArgs,
            handler=_call_list_documents,
        )
    )
    return reg


default_tool_registry = _build_default_registry()
