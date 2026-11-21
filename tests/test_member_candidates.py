"""库级候选人端点：让库 admin 能按用户名找到要授权的人。

为什么单开这个端点而不是放开 /api/users：那个接口是 require_admin（系统管理员），
而库级 admin 管成员时同样需要“按名字找 user_id”。两条路若共用，就要么把用户列表
对整个系统放开，要么库 admin 用不了自己本就有的授权能力。这里给一条**窄**路：

  · 鉴权用库级 admin（ensure_kb_permission PERM_ADMIN），不是系统管理员；
  · 复用同一个 UserBrief（id + username，无 email / 无 password_hash）；
  · 必须带 keyword（不提供“列出全站用户”的入口）—— 不授权时一个名字也看不到。

与现有成员端点的边界一起测：库 admin 能搜 → 能授权；read / write / 无关用户 → 都拿不到。
"""

from tests.test_knowledge import _create_kb


def _grant(client, admin_headers, kb_id, user_id, permission):
    return client.post(
        f"/api/knowledge/{kb_id}/members",
        json={"user_id": user_id, "permission": permission},
        headers=admin_headers,
    )


def test_kb_admin_can_search_candidates(client, make_user):
    """库级 admin（非系统管理员）能按用户名找到候选，且只回最小字段。"""
    sys_admin = make_user("admin")
    kb_admin = make_user("employee")
    target = make_user("employee")
    kb_id = _create_kb(client, sys_admin["headers"]).json()["data"]["id"]
    _grant(client, sys_admin["headers"], kb_id, kb_admin["id"], "admin")

    r = client.get(
        f"/api/knowledge/{kb_id}/member-candidates",
        params={"keyword": target["username"]},
        headers=kb_admin["headers"],
    )
    assert r.json()["code"] == 0, r.json()
    data = r.json()["data"]
    assert [u["id"] for u in data] == [target["id"]]
    assert set(data[0]) == {"id", "username"}, "只能回最小字段，不能带 email/role"
    assert data[0]["username"] == target["username"]


def test_candidates_requires_keyword(client, make_user):
    """不给 keyword 不能列出全站用户 —— 这是“窄路”的边界。"""
    sys_admin = make_user("admin")
    r = client.get(
        f"/api/knowledge/{_create_kb(client, sys_admin['headers']).json()['data']['id']}/member-candidates",
        headers=sys_admin["headers"],
    )
    assert r.json()["code"] == 40000, r.json()


def test_non_admin_cannot_search_candidates(client, make_user):
    """read/write 权限不足(40300)，无关用户看不到库(40400)——与成员端点同一口径。"""
    sys_admin = make_user("admin")
    reader = make_user("employee")
    writer = make_user("employee")
    outsider = make_user("employee")
    kb_id = _create_kb(client, sys_admin["headers"]).json()["data"]["id"]
    _grant(client, sys_admin["headers"], kb_id, reader["id"], "read")
    _grant(client, sys_admin["headers"], kb_id, writer["id"], "write")

    # 能看到库但权限不够 → 40300（与 list_members 一致，不泄露"库不存在"）
    for who in (reader, writer):
        r = client.get(
            f"/api/knowledge/{kb_id}/member-candidates",
            params={"keyword": "u"},
            headers=who["headers"],
        )
        assert r.json()["code"] == 40300, (who["username"], r.json())
    # 完全无权 → 40400（防枚举）
    r = client.get(
        f"/api/knowledge/{kb_id}/member-candidates",
        params={"keyword": "u"},
        headers=outsider["headers"],
    )
    assert r.json()["code"] == 40400, r.json()


def test_candidates_nonexistent_kb_is_indistinguishable(client, make_user):
    """无权限与不存在仍然同码同文案（与成员列表一致，防枚举）。"""
    outsider = make_user("employee")
    denied = client.get(
        "/api/knowledge/99999999/member-candidates",
        params={"keyword": "u"},
        headers=outsider["headers"],
    ).json()
    # 用一个真实存在的库、但请求者无权，来比对文案
    sys_admin = make_user("admin")
    kb_id = _create_kb(client, sys_admin["headers"]).json()["data"]["id"]
    no_access = client.get(
        f"/api/knowledge/{kb_id}/member-candidates",
        params={"keyword": "u"},
        headers=outsider["headers"],
    ).json()
    assert denied["code"] == no_access["code"] == 40400
    assert denied["message"] == no_access["message"]


def test_candidates_match_member_endpoint_permission(client, make_user):
    """端到端：库 admin 搜到的人能真的被授权，read 用户搜不到也授不了权。"""
    sys_admin = make_user("admin")
    kb_admin = make_user("employee")
    target = make_user("employee")
    kb_id = _create_kb(client, sys_admin["headers"]).json()["data"]["id"]
    _grant(client, sys_admin["headers"], kb_id, kb_admin["id"], "admin")

    found = client.get(
        f"/api/knowledge/{kb_id}/member-candidates",
        params={"keyword": target["username"]},
        headers=kb_admin["headers"],
    ).json()["data"]
    assert target["id"] in [u["id"] for u in found]

    granted = _grant(client, kb_admin["headers"], kb_id, target["id"], "read")
    assert granted.json()["code"] == 0, granted.json()
