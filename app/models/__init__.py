"""模型导出。

集中在这里导入，好处有两个：
1. 别处只要 `from app.models import User` 就行
2. `init_db()` 里导入本包后，Base.metadata 才能拿到全部表定义
"""

from app.models.agent_log import AgentLog
from app.models.audit_log import (
    ACTION_GROUP_CREATE,
    ACTION_GROUP_DELETE,
    ACTION_GROUP_GRANT,
    ACTION_GROUP_MEMBER_ADD,
    ACTION_GROUP_MEMBER_REMOVE,
    ACTION_GROUP_REVOKE,
    ACTION_KB_CREATE,
    ACTION_KB_DELETE,
    ACTION_MEMBER_GRANT,
    ACTION_MEMBER_REVOKE,
    ACTION_ROLE_CHANGE,
    ALL_ACTIONS,
    AuditLog,
)
from app.models.conversation import TITLE_MAX_LENGTH, Conversation
from app.models.document import (
    ALL_STATUSES,
    ALL_VECTOR_STATUSES,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
    VECTOR_STATUS_FAILED,
    VECTOR_STATUS_INDEXED,
    VECTOR_STATUS_NONE,
    VECTOR_STATUS_PROCESSING,
    Document,
)
from app.models.document_chunk import DocumentChunk
from app.models.document_parent_chunk import DocumentParentChunk
from app.models.ingestion_job import (
    ALL_JOB_STATUSES,
    ALL_JOB_TYPES,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    JOB_TYPE_INGEST,
    JOB_TYPE_VECTORIZE_DOC,
    JOB_TYPE_VECTORIZE_KB,
    IngestionJob,
)
from app.models.knowledge_base import KnowledgeBase
from app.models.knowledge_base_faq import (
    ANSWER_MAX_LENGTH as FAQ_ANSWER_MAX_LENGTH,
    FAQ_MAX_PER_KB,
    QUESTION_MAX_LENGTH as FAQ_QUESTION_MAX_LENGTH,
    KnowledgeBaseFaq,
)
from app.models.knowledge_base_member import KnowledgeBaseMember
from app.models.message import ALL_ROLES, ROLE_ASSISTANT, ROLE_USER, Message
from app.models.message_feedback import (
    ALL_RATINGS,
    ALL_REASONS,
    ALL_STATUSES as ALL_FEEDBACK_STATUSES,
    COMMENT_MAX_LENGTH as FEEDBACK_COMMENT_MAX_LENGTH,
    RATING_DOWN,
    RATING_UP,
    STATUS_EXPORTED_EVAL as FEEDBACK_STATUS_EXPORTED_EVAL,
    STATUS_IGNORED as FEEDBACK_STATUS_IGNORED,
    STATUS_OPEN as FEEDBACK_STATUS_OPEN,
    STATUS_RESOLVED_DOC as FEEDBACK_STATUS_RESOLVED_DOC,
    STATUS_RESOLVED_FAQ as FEEDBACK_STATUS_RESOLVED_FAQ,
    MessageFeedback,
)
from app.models.qa_telemetry import QaTelemetry
from app.models.role import Role
from app.models.user import User
from app.models.user_group import KnowledgeBaseGroupGrant, UserGroup, UserGroupMember
from app.models.user_identity import UserIdentity
from app.models.user_memory import CONTENT_MAX_LENGTH as MEMORY_MAX_LENGTH, UserMemory

__all__ = [
    "ACTION_KB_CREATE",
    "ACTION_KB_DELETE",
    "ACTION_MEMBER_GRANT",
    "ACTION_MEMBER_REVOKE",
    "ACTION_ROLE_CHANGE",
    "ALL_ACTIONS",
    "ALL_JOB_STATUSES",
    "ALL_JOB_TYPES",
    "ALL_RATINGS",
    "ALL_REASONS",
    "ALL_ROLES",
    "ALL_STATUSES",
    "ALL_VECTOR_STATUSES",
    "FAQ_ANSWER_MAX_LENGTH",
    "FAQ_MAX_PER_KB",
    "FAQ_QUESTION_MAX_LENGTH",
    "FEEDBACK_COMMENT_MAX_LENGTH",
    "JOB_STATUS_FAILED",
    "JOB_STATUS_QUEUED",
    "JOB_STATUS_RUNNING",
    "JOB_STATUS_SUCCEEDED",
    "JOB_TYPE_INGEST",
    "JOB_TYPE_VECTORIZE_DOC",
    "JOB_TYPE_VECTORIZE_KB",
    "MEMORY_MAX_LENGTH",
    "RATING_DOWN",
    "RATING_UP",
    "ROLE_ASSISTANT",
    "ROLE_USER",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "STATUS_PENDING",
    "STATUS_PROCESSING",
    "TITLE_MAX_LENGTH",
    "VECTOR_STATUS_FAILED",
    "VECTOR_STATUS_INDEXED",
    "VECTOR_STATUS_NONE",
    "VECTOR_STATUS_PROCESSING",
    "AgentLog",
    "AuditLog",
    "Conversation",
    "Document",
    "DocumentChunk",
    "DocumentParentChunk",
    "IngestionJob",
    "KnowledgeBase",
    "KnowledgeBaseFaq",
    "KnowledgeBaseMember",
    "Message",
    "MessageFeedback",
    "Role",
    "User",
    "UserMemory",
]
