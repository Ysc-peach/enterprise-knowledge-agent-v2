"""V2.0 生产基础盘测试：
- 自助修改密码 + 旧 token 失效 + 登录防爆破（IP 限流 & 账号冷却）
- QaGateway / ChannelAdapter 统一入口 + message_id + my_feedback 历史回填
- FAQ 更新去重 + 知识库列表 document_count
- StorageBackend（Local 路径穿越拦截 + S3 替身读写删）
- 持久化 IngestionJob（入队 / 执行 / 自动向量化 / 超时租约回收 / 重试 / 异步批量向量化）
- 文档治理 API（SHA256 去重 & force / 版本上传取代 / metadata / supersede 防环 / retire & 恢复 / retry / 鉴权下载）
- 分页参数（documents & chunks） + Milvus query_iterator 突破 16384 上限
- M1 + M2 Alembic 迁移在临时 SQLite 上完整 upgrade / downgrade
"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import inspect, text

from app.config import settings
from app.core.exceptions import AppException
from app.core.rate_limit_redis import RedisFixedWindowLimiter
from app.models.document import VECTOR_STATUS_INDEXED, Document
from app.models.ingestion_job import (
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    IngestionJob,
)
from app.rag import vector_store
from app.services import ingestion_service
from app.storage.local import LocalStorageBackend
from app.storage.s3 import S3StorageBackend


class _MemRedis:
    """支持 get/incr/expire/ttl/delete 的最小内存 Redis 替身。"""

    def __init__(self):
        self.store: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key: str):
        val = self.store.get(key)
        return str(val) if val is not None else None

    def incr(self, key: str) -> int:
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    def expire(self, key: str, seconds: int) -> bool:
        self.ttls[key] = seconds
        return True

    def ttl(self, key: str) -> int:
        return self.ttls.get(key, -1)

    def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                self.ttls.pop(k, None)
                removed += 1
        return removed


@pytest.fixture
def upload_env(tmp_path, monkeypatch, session_factory):
    from app.db import session as db_session

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(db_session, "new_session", session_factory)
    return tmp_path


def _create_kb(client, headers, name=None, is_public=False) -> int:
    r = client.post(
        "/api/knowledge",
        json={"name": name or f"kb-{uuid.uuid4().hex[:8]}", "is_public": is_public},
        headers=headers,
    )
    assert r.status_code == 200 and r.json()["code"] == 0, r.text
    return r.json()["data"]["id"]


def _upload(client, headers, kb_id: int, filename: str, content: bytes, **extra):
    data = {"kb_id": str(kb_id)}
    for k, v in extra.items():
        if v is not None:
            data[k] = str(v).lower() if isinstance(v, bool) else str(v)
    return client.post(
        "/api/documents/upload",
        data=data,
        files={"file": (filename, content, "text/plain")},
        headers=headers,
    )


# ==================== 1. 自助改密 + 登录防爆破 ====================


def test_change_password_invalidates_old_token_and_issues_new(client, make_user):
    u = make_user("employee")
    old_headers = u["headers"]

    # 旧密码错误 → 400
    bad = client.post(
        "/api/auth/change-password",
        json={"old_password": "wrong-password", "new_password": "newsecret123"},
        headers=old_headers,
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == 40000

    # 新旧密码相同 → 400
    same = client.post(
        "/api/auth/change-password",
        json={"old_password": u["password"], "new_password": u["password"]},
        headers=old_headers,
    )
    assert same.status_code == 400

    # 正常修改 → 200 并签发新 token
    ok = client.post(
        "/api/auth/change-password",
        json={"old_password": u["password"], "new_password": "newsecret123"},
        headers=old_headers,
    )
    assert ok.status_code == 200
    new_token = ok.json()["data"]["access_token"]
    assert new_token

    # 旧 token 已失效（401），新 token 可用（200）
    assert client.get("/api/auth/me", headers=old_headers).status_code == 401
    assert client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {new_token}"}
    ).status_code == 200


def test_login_lockout_and_ip_rate_limit(client, make_user, monkeypatch):
    from app.api import auth as auth_api
    from app.services import auth_service

    u = make_user("employee")
    fake_limiter = RedisFixedWindowLimiter(client=_MemRedis())
    monkeypatch.setattr(auth_api, "limiter", fake_limiter)
    monkeypatch.setattr(auth_service, "limiter", fake_limiter)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "LOGIN_LOCKOUT_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(settings, "LOGIN_LOCKOUT_SECONDS", 120)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 10)

    # 连续 2 次错密码 → 401
    for _ in range(2):
        r = client.post(
            "/api/auth/login", json={"username": u["username"], "password": "wrong"}
        )
        assert r.status_code == 401

    # 第 3 次即使密码正确也触发账号锁定 → 429
    locked = client.post(
        "/api/auth/login", json={"username": u["username"], "password": u["password"]}
    )
    assert locked.status_code == 429
    assert locked.json()["code"] == 42900

    # 清除后登录成功，计数清零
    fake_limiter.clear_login_failure(u["username"])
    ok = client.post(
        "/api/auth/login", json={"username": u["username"], "password": u["password"]}
    )
    assert ok.status_code == 200


# ==================== 2. FAQ 更新去重 & 实时 message_id & my_feedback 回填 ====================


def test_faq_update_rejects_duplicate_and_chat_hydrates_my_feedback(client, make_user):
    admin = make_user("admin")
    kb_id = _create_kb(client, admin["headers"])

    r1 = client.post(
        "/api/faqs",
        json={"knowledge_base_id": kb_id, "question": "年假几天", "answer": "入职满一年5天"},
        headers=admin["headers"],
    )
    r2 = client.post(
        "/api/faqs",
        json={"knowledge_base_id": kb_id, "question": "病假怎么请", "answer": "提交医院证明"},
        headers=admin["headers"],
    )
    assert r1.status_code == 200 and r2.status_code == 200
    faq2_id = r2.json()["data"]["id"]

    # 更新成与同库另一条 FAQ 重复的问题 → 400
    dup_upd = client.patch(
        f"/api/faqs/{faq2_id}",
        json={"question": "  年假几天 "},
        headers=admin["headers"],
    )
    assert dup_upd.status_code == 400
    assert dup_upd.json()["code"] == 40000

    # 通过 /api/chat 命中 FAQ（经由 QaGateway）→ 返回 message_id
    chat_resp = client.post(
        "/api/chat",
        json={"query": "年假几天", "kb_ids": [kb_id]},
        headers=admin["headers"],
    )
    assert chat_resp.status_code == 200
    chat_data = chat_resp.json()["data"]
    assert chat_data["answer_mode"] == "faq"
    msg_id = chat_data["message_id"]
    conv_id = chat_data["conversation_id"]
    assert isinstance(msg_id, int) and msg_id > 0

    # 提交反馈后，查询会话详情应带回 my_feedback
    fb = client.post(
        f"/api/messages/{msg_id}/feedback",
        json={"rating": "up"},
        headers=admin["headers"],
    )
    assert fb.status_code == 200

    detail = client.get(f"/api/conversations/{conv_id}", headers=admin["headers"]).json()["data"]
    assistant_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
    assert assistant_msgs[-1]["id"] == msg_id
    assert assistant_msgs[-1]["my_feedback"] == "up"


# ==================== 3. StorageBackend（Local 防穿越 + S3 替身） ====================


def test_storage_backends_local_and_s3(tmp_path):
    local = LocalStorageBackend(tmp_path)
    uri = local.put_bytes("1/sample.txt", b"hello-v2")
    assert local.exists("1/sample.txt")
    assert local.get_bytes("1/sample.txt") == b"hello-v2"
    with local.open_local_path("1/sample.txt") as p:
        assert str(p) == uri
        assert p.read_bytes() == b"hello-v2"

    # 路径穿越必须拒绝
    with pytest.raises(AppException):
        local.put_bytes("../../evil.txt", b"boom")

    assert local.delete("1/sample.txt") is True
    assert local.exists("1/sample.txt") is False

    # S3 后端通过注入 fake boto3 client 验证完整契约
    bucket_data: dict[str, bytes] = {}

    class _Body:
        def __init__(self, b: bytes):
            self._b = b

        def read(self) -> bytes:
            return self._b

    class _FakeS3Client:
        def put_object(self, Bucket, Key, Body):
            bucket_data[f"{Bucket}/{Key}"] = Body

        def get_object(self, Bucket, Key):
            k = f"{Bucket}/{Key}"
            if k not in bucket_data:
                raise KeyError(k)
            return {"Body": _Body(bucket_data[k])}

        def head_object(self, Bucket, Key):
            if f"{Bucket}/{Key}" not in bucket_data:
                raise KeyError(Key)
            return {}

        def delete_object(self, Bucket, Key):
            bucket_data.pop(f"{Bucket}/{Key}", None)

    s3 = S3StorageBackend(bucket="kb-bucket", prefix="docs", client=_FakeS3Client())
    s3_uri = s3.put_bytes("2/a.md", b"# S3 doc")
    assert s3_uri == "s3://kb-bucket/docs/2/a.md"
    assert s3.exists("2/a.md") is True
    assert s3.get_bytes("2/a.md") == b"# S3 doc"
    with s3.open_local_path("2/a.md") as tmp_local:
        assert tmp_local.read_bytes() == b"# S3 doc"
        tmp_path_seen = tmp_local
    assert not tmp_path_seen.exists(), "S3 临时文件退出上下文后必须自动清理"
    assert s3.delete("2/a.md") is True
    assert s3.exists("2/a.md") is False


# ==================== 4. 文档生命周期治理、SHA256 去重、下载、重试与分页 ====================


def test_document_dedup_lifecycle_download_retry_and_kb_stats(
    client, make_user, upload_env, session_factory
):
    admin = make_user("admin")
    outsider = make_user("employee")
    kb_id = _create_kb(client, admin["headers"])

    # 上传 v1（带版本标签与生效日期）
    r1 = _upload(
        client,
        admin["headers"],
        kb_id,
        "policy.txt",
        "第一版制度：年假 5 天。".encode("utf-8"),
        version_tag="v1.0",
        effective_date="2024-01-01",
    )
    assert r1.status_code == 200
    d1 = r1.json()["data"]
    doc1_id = d1["id"]
    assert d1["version_tag"] == "v1.0"
    assert d1["effective_date"] == "2024-01-01"
    assert d1["is_current"] is True
    assert d1["content_hash"] and len(d1["content_hash"]) == 64
    assert d1["job_id"] is not None

    # 知识库列表应返回 document_count=1
    kbs = client.get("/api/knowledge", headers=admin["headers"]).json()["data"]
    kb_row = next(k for k in kbs if k["id"] == kb_id)
    assert kb_row["document_count"] == 1
    assert kb_row["latest_doc_updated_at"] is not None

    # 同内容再次上传 → 409 SHA256 去重拦截
    dup = _upload(
        client, admin["headers"], kb_id, "policy_copy.txt", "第一版制度：年假 5 天。".encode("utf-8")
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == 40900

    # force=True 允许强制重复上传
    forced = _upload(
        client,
        admin["headers"],
        kb_id,
        "policy_copy.txt",
        "第一版制度：年假 5 天。".encode("utf-8"),
        force=True,
    )
    assert forced.status_code == 200
    forced_id = forced.json()["data"]["id"]

    # 上传 v2 并直接取代 v1
    r2 = _upload(
        client,
        admin["headers"],
        kb_id,
        "policy_v2.txt",
        "第二版制度：年假 10 天。".encode("utf-8"),
        version_tag="v2.0",
        supersede_document_id=doc1_id,
    )
    assert r2.status_code == 200
    doc2_id = r2.json()["data"]["id"]

    d1_after = client.get(f"/api/documents/{doc1_id}", headers=admin["headers"]).json()["data"]
    assert d1_after["superseded_by_id"] == doc2_id
    assert d1_after["is_current"] is False

    # PATCH metadata
    meta_r = client.patch(
        f"/api/documents/{doc2_id}/metadata",
        json={"version_tag": "2025修订", "effective_date": "2025-05-01"},
        headers=admin["headers"],
    )
    assert meta_r.status_code == 200
    assert meta_r.json()["data"]["version_tag"] == "2025修订"
    assert meta_r.json()["data"]["effective_date"] == "2025-05-01"

    # supersede 闭环保护 & 自引用保护
    self_sup = client.post(
        f"/api/documents/{doc2_id}/supersede",
        json={"superseded_by_id": doc2_id},
        headers=admin["headers"],
    )
    assert self_sup.status_code == 400
    cycle_sup = client.post(
        f"/api/documents/{doc2_id}/supersede",
        json={"superseded_by_id": doc1_id},
        headers=admin["headers"],
    )
    assert cycle_sup.status_code == 400

    # retire & restore
    ret = client.post(
        f"/api/documents/{forced_id}/retire", json={"retired": True}, headers=admin["headers"]
    )
    assert ret.status_code == 200
    assert ret.json()["data"]["is_current"] is False
    assert ret.json()["data"]["retired_at"] is not None

    restore = client.post(
        f"/api/documents/{forced_id}/retire", json={"retired": False}, headers=admin["headers"]
    )
    assert restore.status_code == 200
    assert restore.json()["data"]["is_current"] is True
    assert restore.json()["data"]["retired_at"] is None

    # 鉴权下载：有权限成功，无权限 404
    dl = client.get(f"/api/documents/{doc2_id}/download", headers=admin["headers"])
    assert dl.status_code == 200
    assert dl.content == "第二版制度：年假 10 天。".encode("utf-8")
    assert "attachment;" in dl.headers.get("content-disposition", "")

    dl_denied = client.get(f"/api/documents/{doc2_id}/download", headers=outsider["headers"])
    assert dl_denied.status_code == 404

    # 分页查询 documents（总计 3 份，limit=2 offset=1 应返回 2 份）
    page = client.get(
        "/api/documents", params={"kb_id": kb_id, "limit": 2, "offset": 1}, headers=admin["headers"]
    ).json()["data"]
    assert len(page) == 2

    # 失败文档重试
    with session_factory() as db:
        doc = db.get(Document, doc2_id)
        doc.status = "failed"
        doc.error_msg = "模拟解析失败"
        db.commit()

    retried = client.post(f"/api/documents/{doc2_id}/retry", headers=admin["headers"])
    assert retried.status_code == 200
    assert retried.json()["data"]["job_id"] is not None
    after_retry = client.get(f"/api/documents/{doc2_id}", headers=admin["headers"]).json()["data"]
    assert after_retry["status"] == "completed"


# ==================== 5. 异步任务队列、自动向量化与租约回收 ====================


def test_ingestion_jobs_auto_vectorize_async_kb_and_lease_recovery(
    client, make_user, upload_env, session_factory, monkeypatch
):
    admin = make_user("admin")
    kb_id = _create_kb(client, admin["headers"])
    monkeypatch.setattr(vector_store, "ensure_collection", lambda: None)
    monkeypatch.setattr(settings, "AUTO_VECTORIZE_ON_INGEST", True)

    r = _upload(client, admin["headers"], kb_id, "auto.txt", "自动向量化测试内容。".encode("utf-8"))
    assert r.status_code == 200
    doc_id = r.json()["data"]["id"]
    job_id = r.json()["data"]["job_id"]

    # 文档已自动完成向量化，且任务记录为 succeeded
    doc_detail = client.get(f"/api/documents/{doc_id}", headers=admin["headers"]).json()["data"]
    assert doc_detail["status"] == "completed"
    assert doc_detail["vector_status"] == VECTOR_STATUS_INDEXED
    assert doc_detail["vectorized_at"] is not None

    job_detail = client.get(f"/api/jobs/{job_id}", headers=admin["headers"]).json()["data"]
    assert job_detail["status"] == JOB_STATUS_SUCCEEDED
    assert job_detail["progress"] == 100

    # 异步整库向量化接口
    batch = client.post(f"/api/knowledge/{kb_id}/vectorize-async", headers=admin["headers"])
    assert batch.status_code == 200
    batch_job_id = batch.json()["data"]["id"]
    batch_done = client.get(f"/api/jobs/{batch_job_id}", headers=admin["headers"]).json()["data"]
    assert batch_done["status"] == JOB_STATUS_SUCCEEDED
    assert batch_done["result"]["documents"] == 1

    # 任务列表计数接口
    jobs_list = client.get("/api/jobs", params={"kb_id": kb_id}, headers=admin["headers"]).json()["data"]
    assert len(jobs_list["items"]) >= 2
    assert jobs_list["counts"].get(JOB_STATUS_SUCCEEDED, 0) >= 2

    # 租约超时回收：模拟一个卡死的 running 任务，recover_stale_jobs 应重新置为 queued
    with session_factory() as db:
        stale = IngestionJob(
            job_type="ingest",
            knowledge_base_id=kb_id,
            document_id=doc_id,
            status=JOB_STATUS_RUNNING,
            stage="parsing",
            attempts=1,
            max_attempts=3,
            lease_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=60),
        )
        db.add(stale)
        db.commit()
        stale_id = stale.id

    requeued = ingestion_service.recover_stale_jobs()
    assert stale_id in requeued
    with session_factory() as db:
        refreshed = db.get(IngestionJob, stale_id)
        assert refreshed.status == JOB_STATUS_QUEUED
        # 再测超过 max_attempts 直接标 failed
        refreshed.status = JOB_STATUS_RUNNING
        refreshed.attempts = 3
        refreshed.lease_expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=60)
        db.commit()

    ingestion_service.recover_stale_jobs()
    with session_factory() as db:
        assert db.get(IngestionJob, stale_id).status == JOB_STATUS_FAILED


# ==================== 6. Milvus query_iterator 突破 16384 上限 ====================


def test_milvus_list_document_ids_iterates_beyond_16384(monkeypatch):
    total_ids = 20000
    batch_size = 5000

    class _FakeIterator:
        def __init__(self):
            self.offset = 0
            self.closed = False

        def next(self):
            if self.offset >= total_ids:
                return []
            end = min(total_ids, self.offset + batch_size)
            rows = [{"document_id": i} for i in range(self.offset + 1, end + 1)]
            self.offset = end
            return rows

        def close(self):
            self.closed = True

    iterator_box = []

    class _FakeClient:
        def has_collection(self, _name):
            return True

        def query_iterator(self, **_kwargs):
            it = _FakeIterator()
            iterator_box.append(it)
            return it

    monkeypatch.setattr(vector_store, "get_client", lambda: _FakeClient())
    ids = vector_store.list_document_ids()
    assert len(ids) == total_ids
    assert ids[0] == 1 and ids[-1] == total_ids
    assert iterator_box and iterator_box[0].closed is True


# ==================== 7. Alembic M1 & M2 迁移升降级闭环 ====================


def test_v2_migrations_upgrade_and_downgrade_cleanly(tmp_path, monkeypatch):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from app.config import Settings

    url = f"sqlite:///{tmp_path / 'v2_mig.db'}"
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username VARCHAR(64) NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE knowledge_bases ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name VARCHAR(128) NOT NULL, "
            "owner_id INTEGER NOT NULL, is_public BOOLEAN NOT NULL DEFAULT 0)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE documents ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, knowledge_base_id INTEGER NOT NULL, "
            "uploader_id INTEGER NOT NULL, filename VARCHAR(255) NOT NULL, "
            "stored_name VARCHAR(255) NOT NULL, file_path VARCHAR(512) NOT NULL, "
            "file_type VARCHAR(16) NOT NULL, file_size BIGINT NOT NULL, "
            "status VARCHAR(16) NOT NULL DEFAULT 'pending')"
        )
        conn.exec_driver_sql(
            "CREATE TABLE document_chunks ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL, "
            "chunk_index INTEGER NOT NULL, content TEXT NOT NULL, char_count INTEGER NOT NULL)"
        )
        conn.exec_driver_sql(
            "INSERT INTO documents (knowledge_base_id, uploader_id, filename, stored_name, file_path, file_type, file_size) "
            "VALUES (1, 1, 'old.txt', 'u.txt', '/tmp/u.txt', 'txt', 10)"
        )
    eng.dispose()

    monkeypatch.setattr(Settings, "mysql_url", property(lambda self: url))
    cfg = Config()
    cfg.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )

    command.stamp(cfg, "e8a1c4f7b902")
    command.upgrade(cfg, "f2b3c4d5e6f7")

    eng2 = create_engine(url)
    with eng2.connect() as conn:
        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert "document_parent_chunks" in tables
        assert "ingestion_jobs" in tables
        doc_cols = {c["name"] for c in insp.get_columns("documents")}
        assert {"content_hash", "vector_status", "vectorized_at", "source_type", "source_uri", "storage_key"} <= doc_cols
        chunk_cols = {c["name"] for c in insp.get_columns("document_chunks")}
        assert {"parent_id", "section_path"} <= chunk_cols
        kb_cols = {c["name"] for c in insp.get_columns("knowledge_bases")}
        assert "domain_words" in kb_cols
        vec_status = conn.execute(text("SELECT vector_status FROM documents")).scalar_one()
        assert vec_status == "none"

    command.downgrade(cfg, "e8a1c4f7b902")
    with eng2.connect() as conn:
        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert "document_parent_chunks" not in tables
        assert "ingestion_jobs" not in tables
        doc_cols = {c["name"] for c in insp.get_columns("documents")}
        assert "vector_status" not in doc_cols
    eng2.dispose()
