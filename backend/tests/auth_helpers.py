"""测试共享认证辅助: 创建带凭证用户 + 真实窗口会话登录。

业务 API 已统一改为窗口会话认证(iesplan.api.auth, Bearer/Cookie),
测试以 POST /api/auth/login 获取窗口凭证, 不再使用 X-User-Id 模拟头。

login_headers 在同一 TestClient 实例内按用户缓存 token，以复用测试会话。
"""

from __future__ import annotations

from dataclasses import asdict
from types import SimpleNamespace

from device_testkit import seed_official_devices
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from iesplan.application import identity

#: 测试用户统一密码(与 make_user 创建的凭证一致)
DEFAULT_PASSWORD = "Test12345"


def make_user(
    db: Session, username: str, role: str = "engineer", password: str = DEFAULT_PASSWORD
) -> SimpleNamespace:
    """创建带密码凭证的测试用户(首登不强制改密, 可真实登录)。

    身份服务返回不可变的域记录( frozen slots, 不可附加属性), 此处以
    SimpleNamespace 快照返回(携带记录全部字段 + _test_password 测试口令)。
    """
    user = identity.create_user(
        db, username, password, role=role, force_password_change=False, display_name=username
    )
    seed_official_devices(db, user.id)
    db.commit()
    return SimpleNamespace(**asdict(user), _test_password=password)


def login_headers(client: TestClient, user: SimpleNamespace) -> dict[str, str]:
    """以窗口会话登录并返回 Bearer 头(同一 client 内按用户缓存)。"""
    try:
        cache: dict[int, str] = client._auth_tokens  # type: ignore[attr-defined]
    except AttributeError:
        cache = client._auth_tokens = {}  # type: ignore[attr-defined]
    token = cache.get(user.id)
    if token is None:
        password = getattr(user, "_test_password", DEFAULT_PASSWORD)
        resp = client.post(
            "/api/auth/login", json={"username": user.username, "password": password}
        )
        assert resp.status_code == 200, resp.text
        token = resp.json()["token"]
        cache[user.id] = token
    return {"Authorization": f"Bearer {token}"}
