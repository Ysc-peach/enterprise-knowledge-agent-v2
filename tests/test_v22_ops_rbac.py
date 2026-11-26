"""V2.2 端到端测试：部门/用户组 RBAC、SSO AuthProvider、FAQ 归一化与同义问法、Bad Case 飞轮、遥测看板与 Prometheus 指标。"""

import uuid

from sqlalchemy import select

from app.config import settings
from app.models import (
    AuditLog,
    Conversation,
    Message,
    QaTelemetry,
    User,
    UserIdentity,
)
from app.services import knowledge_service


def _create_kb(client, headers, name=None, is_public=False):
    name = name or f"kb-{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/knowledge",
        json={"name": name, "description": "v22", "is_public": is_public},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


# ==================== 1. 部门 / 用户组 RBAC + 权限合并 + 撤权联动 + 审计 ====================


def test_group_rbac_merge_revocation_and_audit(client, make_user, session_factory):
    admin = make_user("admin")
    emp = make_user("employee")
    kb_id = _create_kb(client, admin["headers"], is_public=False)

    # 创建父部门与子部门
    r_parent = client.post(
        "/api/groups",
        json={"name": "产研中心", "code": "rd_center", "description": "一级部门"},
        headers=admin["headers"],
    )
    assert r_parent.status_code == 200, r_parent.text
    parent_gid = r_parent.json()["data"]["id"]

    r_child = client.post(
        "/api/groups",
        json={"name": "平台组", "code": "rd_platform", "parent_id": parent_gid},
        headers=admin["headers"],
    )
    assert r_child.status_code == 200
    child_gid = r_child.json()["data"]["id"]

    # 防环校验：不能把子部门设为父部门的上级
    r_cycle = client.put(
        f"/api/groups/{parent_gid}",
        json={"parent_id": child_gid},
        headers=admin["headers"],
    )
    assert r_cycle.status_code == 400

    # 普通员工不能管理部门
    assert client.get("/api/groups", headers=emp["headers"]).status_code == 403

    # 初始 emp 无权访问私有知识库
    assert client.get(f"/api/knowledge/{kb_id}", headers=emp["headers"]).status_code == 404

    # 给 emp 个人只读权限，同时把 emp 加入平台组并按组授予 write 权限
    r_m = client.post(
        f"/api/knowledge/{kb_id}/members",
        json={"user_id": emp["id"], "permission": "read"},
        headers=admin["headers"],
    )
    assert r_m.status_code == 200

    r_add = client.post(
        f"/api/groups/{child_gid}/members",
        json={"user_id": emp["id"]},
        headers=admin["headers"],
    )
    assert r_add.status_code == 200

    r_gg = client.post(
        f"/api/knowledge/{kb_id}/group-grants",
        json={"group_id": child_gid, "permission": "write"},
        headers=admin["headers"],
    )
    assert r_gg.status_code == 200

    # 权限合并取最高档位：personal(read) + group(write) -> write
    detail = client.get(f"/api/knowledge/{kb_id}", headers=emp["headers"]).json()["data"]
    assert detail["my_permission"] == "write"

    # 撤掉个人权限，emp 仍通过组拥有 write 权限
    assert client.delete(
        f"/api/knowledge/{kb_id}/members/{emp['id']}", headers=admin["headers"]
    ).status_code == 200
    assert (
        client.get(f"/api/knowledge/{kb_id}", headers=emp["headers"]).json()["data"]["my_permission"]
        == "write"
    )

    # 造一条引用该知识库的历史问答
    with session_factory() as db:
        conv = Conversation(user_id=emp["id"], title="组权限验证")
        db.add(conv)
        db.flush()
        db.add(Message(conversation_id=conv.id, role="user", content="机密数据是什么"))
        db.add(
            Message(
                conversation_id=conv.id,
                role="assistant",
                content="这是平台组机密答案 [1]。",
                sources=[
                    {
                        "index": 1,
                        "chunk_id": 1,
                        "document_id": 1,
                        "document_name": "secret.md",
                        "knowledge_base_id": kb_id,
                        "page_number": None,
                        "score": 0.9,
                        "retrieval_path": "vector",
                        "snippet": "秘密",
                        "transcribed": False,
                    }
                ],
                meta={"answer_mode": "grounded", "hit": True, "searched_kb_ids": [kb_id]},
            )
        )
        db.commit()
        conv_id = conv.id

    # 移出组后：立即失去库访问权，且历史会话回放自动脱敏
    assert client.delete(
        f"/api/groups/{child_gid}/members/{emp['id']}", headers=admin["headers"]
    ).status_code == 200
    assert client.get(f"/api/knowledge/{kb_id}", headers=emp["headers"]).status_code == 404

    conv_detail = client.get(f"/api/conversations/{conv_id}", headers=emp["headers"]).json()["data"]
    assert conv_detail["messages"][1]["meta"]["redacted"] is True
    assert conv_detail["messages"][1]["sources"] == []

    # 撤销组授权并删除子组
    assert client.delete(
        f"/api/knowledge/{kb_id}/group-grants/{child_gid}", headers=admin["headers"]
    ).status_code == 200
    assert client.delete(f"/api/groups/{child_gid}", headers=admin["headers"]).status_code == 200

    # 审计表应完整记录所有组管理与组授权动作
    with session_factory() as db:
        actions = set(db.scalars(select(AuditLog.action)))
        assert {
            "group.create",
            "group.delete",
            "group.member_add",
            "group.member_remove",
            "kb.group_grant",
            "kb.group_revoke",
        }.issubset(actions)


# ==================== 2. AuthProvider 与 SSO 账号（password_hash=NULL） ====================


def test_sso_account_without_local_password_safe(client, make_user, session_factory):
    emp = make_user("employee")
    with session_factory() as db:
        u = db.get(User, emp["id"])
        u.password_hash = None
        db.add(
            UserIdentity(
                user_id=u.id,
                provider="oidc",
                external_subject="oidc-sub-001",
                external_email=u.email,
            )
        )
        db.commit()

    # 本地密码登录对 SSO 无密码账号安全返回 401（不抛 500）
    r_login = client.post(
        "/api/auth/login",
        json={"username": emp["username"], "password": "anypassword"},
    )
    assert r_login.status_code == 401


# ==================== 3. FAQ 归一化匹配与同义问法 aliases ====================


def test_faq_normalization_aliases_and_duplicate_guard(client, make_user):
    admin = make_user("admin")
    emp = make_user("employee")
    kb_id = _create_kb(client, admin["headers"], is_public=True)

    r = client.post(
        "/api/faqs",
        json={
            "knowledge_base_id": kb_id,
            "question": "年假可以休几天？",
            "aliases": ["带薪年假天数", "年假怎么算？"],
            "answer": "入职满 1 年享受 5 天带薪年假。",
        },
        headers=admin["headers"],
    )
    assert r.status_code == 200, r.text
    faq = r.json()["data"]
    assert faq["normalized_question"] == "年假可以休几天"
    assert faq["aliases"] == ["带薪年假天数", "年假怎么算？"]

    # 归一化去重：只差末尾问号/全半角/空格不能重复添加
    r_dup = client.post(
        "/api/faqs",
        json={
            "knowledge_base_id": kb_id,
            "question": " 年假可以休几天? ",
            "answer": "冲突答案",
        },
        headers=admin["headers"],
    )
    assert r_dup.status_code == 400

    # 命中测试 1：去掉问号依然命中主问题
    r_hit1 = client.post(
        "/api/chat",
        json={"query": "年假可以休几天", "kb_ids": [kb_id]},
        headers=emp["headers"],
    )
    assert r_hit1.status_code == 200
    assert r_hit1.json()["data"]["answer_mode"] == "faq"

    # 命中测试 2：通过同义问法 + 标点变化命中
    r_hit2 = client.post(
        "/api/chat",
        json={"query": "年假怎么算!", "kb_ids": [kb_id]},
        headers=emp["headers"],
    )
    assert r_hit2.status_code == 200
    assert r_hit2.json()["data"]["answer_mode"] == "faq"
    assert "5 天" in r_hit2.json()["data"]["answer"]


# ==================== 4. Bad Case 飞轮 + 遥测看板 + X-Request-ID + /api/metrics ====================


def test_bad_case_flywheel_analytics_and_prometheus_metrics(
    client, make_user, session_factory, monkeypatch
):
    admin = make_user("admin")
    emp = make_user("employee")
    kb_id = _create_kb(client, admin["headers"], is_public=True)

    # 先通过 FAQ 触发一次真实问答，验证 qa_telemetry 写入与 X-Request-ID 透传
    client.post(
        "/api/faqs",
        json={
            "knowledge_base_id": kb_id,
            "question": "报销截止日",
            "answer": "每月 25 日前提交报销单。",
        },
        headers=admin["headers"],
    )
    r_ask = client.post(
        "/api/chat",
        json={"query": "报销截止日？", "kb_ids": [kb_id]},
        headers={**emp["headers"], "X-Request-ID": "req-v22-test-001"},
    )
    assert r_ask.status_code == 200
    assert r_ask.headers.get("X-Request-ID") == "req-v22-test-001"
    msg_id = r_ask.json()["data"]["message_id"]

    # 确认 qa_telemetry 落库且带 request_id
    with session_factory() as db:
        tele = list(db.scalars(select(QaTelemetry)))
        assert len(tele) >= 1
        assert tele[-1].request_id == "req-v22-test-001"
        assert tele[-1].mode == "faq"
        assert tele[-1].hit is True

    # 员工点差评
    r_fb = client.post(
        f"/api/messages/{msg_id}/feedback",
        json={"rating": "down", "reason": "信息过时", "comment": "今年改成 28 日了"},
        headers=emp["headers"],
    )
    assert r_fb.status_code == 200
    fb_id = r_fb.json()["data"]["id"]

    # 普通员工无权访问运营接口
    assert client.get("/api/admin/feedbacks", headers=emp["headers"]).status_code == 403
    assert client.get("/api/admin/analytics/overview", headers=emp["headers"]).status_code == 403

    # 管理员查看 Bad Case 列表：能看到原提问与原答案
    r_list = client.get("/api/admin/feedbacks?rating=down", headers=admin["headers"])
    assert r_list.status_code == 200
    items = r_list.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["id"] == fb_id
    assert items[0]["question"] == "报销截止日？"
    assert items[0]["status"] == "open"

    # 导出评测用例 JSON
    r_exp = client.get(
        "/api/admin/feedbacks/export-eval?mark_exported=true",
        headers=admin["headers"],
    )
    assert r_exp.status_code == 200
    exp_data = r_exp.json()["data"]
    assert exp_data["count"] == 1
    assert exp_data["cases"][0]["id"] == f"fb_{fb_id}"
    assert exp_data["cases"][0]["query"] == "报销截止日？"

    # 管理员一键转 FAQ（换个新问题避免与已有 FAQ 重复）
    r_to_faq = client.post(
        f"/api/admin/feedbacks/{fb_id}/to-faq",
        json={
            "knowledge_base_id": kb_id,
            "question": "2026 年报销截止日",
            "answer": "2026 年起每月 28 日前提交报销单。",
            "aliases": ["今年报销截止日"],
        },
        headers=admin["headers"],
    )
    assert r_to_faq.status_code == 200, r_to_faq.text
    assert r_to_faq.json()["data"]["status"] == "resolved_faq"
    assert r_to_faq.json()["data"]["linked_faq_id"] is not None

    # 管理员运营与成本看板聚合数据正确
    r_ana = client.get("/api/admin/analytics/overview?days=7", headers=admin["headers"])
    assert r_ana.status_code == 200
    ana = r_ana.json()["data"]
    assert ana["total_queries"] >= 1
    assert ana["active_users"] >= 1
    assert ana["faq_hit_rate"] > 0
    assert ana["feedback_summary"]["resolved_faq"] == 1
    assert len(ana["daily_trend"]) == 7

    # Prometheus /api/metrics 鉴权与文本输出验证
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", headers=emp["headers"]).status_code == 403

    r_met = client.get("/api/metrics", headers=admin["headers"])
    assert r_met.status_code == 200
    assert "ekb_http_requests_total" in r_met.text
    assert "ekb_qa_requests_total" in r_met.text

    monkeypatch.setattr(settings, "METRICS_TOKEN", "prom-secret-123")
    r_met_tok = client.get("/api/metrics", headers={"X-Metrics-Token": "prom-secret-123"})
    assert r_met_tok.status_code == 200
    assert "ekb_qa_tokens_total" in r_met_tok.text


# ==================== 5. Alembic M3~M6 全链路升降级闭环 ====================


def test_v22_migrations_m3_to_m6_upgrade_and_downgrade(tmp_path, monkeypatch):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    from app.config import Settings

    url = f"sqlite:///{tmp_path / 'v22_mig.db'}"
    monkeypatch.setattr(Settings, "mysql_url", property(lambda self: url))
    cfg = Config()
    cfg.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )

    command.upgrade(cfg, "head")
    eng = create_engine(url)
    with eng.connect() as conn:
        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert {
            "user_groups",
            "user_group_members",
            "knowledge_base_group_grants",
            "user_identities",
            "qa_telemetry",
        } <= tables
        faq_cols = {c["name"] for c in insp.get_columns("knowledge_base_faqs")}
        assert {"normalized_question", "aliases"} <= faq_cols
        fb_cols = {c["name"] for c in insp.get_columns("message_feedbacks")}
        assert {"status", "handled_by", "handled_at", "resolution_note", "linked_faq_id"} <= fb_cols

    command.downgrade(cfg, "f2b3c4d5e6f7")
    with eng.connect() as conn:
        insp = inspect(conn)
        tables = set(insp.get_table_names())
        assert "user_groups" not in tables
        assert "qa_telemetry" not in tables

    command.upgrade(cfg, "head")
    eng.dispose()
