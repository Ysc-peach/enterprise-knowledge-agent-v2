"""异步任务响应模型。"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class IngestionJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_type: str
    document_id: int | None = None
    knowledge_base_id: int
    created_by: int | None = None
    status: str
    stage: str
    progress: int
    attempts: int
    max_attempts: int
    payload: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error_msg: str | None = None
    worker_id: str | None = None
    lease_expires_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class IngestionJobListOut(BaseModel):
    items: list[IngestionJobOut]
    counts: dict[str, int]
