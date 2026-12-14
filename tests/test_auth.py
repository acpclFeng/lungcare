"""RBAC + JWT 的单元测试。

重点不是"能登录"，而是三件容易出事的地方：
1. 关掉开关时必须完全不拦（否则演示当天打不开页面）；
2. 改一个字节的 token 必须被拒（签名校验真的在跑）；
3. 过期 token 必须被拒（不然截图上的 token 能一直用）。
"""

from __future__ import annotations

import os
import sys
import tempfile

import pytest
from fastapi.testclient import TestClient

from api import auth

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("INFER_BACKEND", "stub")
os.environ.setdefault("DATABASE_URL", os.path.join(tempfile.mkdtemp(prefix="lungcare-auth-"), "a.db"))

from api import main  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


def test_password_roundtrip():
    stored = auth.hash_password("demo1234")
    assert stored.startswith("pbkdf2$200000$")
    assert auth.verify_password("demo1234", stored)
    assert not auth.verify_password("demo1235", stored)


def test_password_salt_is_random():
    assert auth.hash_password("x") != auth.hash_password("x")


def test_token_roundtrip():
    t = auth.issue_token("doctor", "doctor")
    p = auth.decode_token(t)
    assert p["sub"] == "doctor" and p["role"] == "doctor"


def test_token_tamper_rejected():
    t = auth.issue_token("doctor", "doctor")
    head, body, sig = t.split(".")
    bad = ".".join([head, body, sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB")])
    with pytest.raises(auth.TokenError):
        auth.decode_token(bad)


def test_token_payload_swap_rejected():
    """把 role 改成 admin 但签名不动——必须失败，这是权限提升的典型攻击。"""
    doctor = auth.issue_token("doctor", "doctor")
    admin = auth.issue_token("admin", "admin")
    forged = doctor.split(".")[0] + "." + admin.split(".")[1] + "." + doctor.split(".")[2]
    with pytest.raises(auth.TokenError):
        auth.decode_token(forged)


def test_expired_token_rejected():
    t = auth.issue_token("doctor", "doctor", ttl=-1)
    with pytest.raises(auth.TokenError) as e:
        auth.decode_token(t)
    assert "过期" in str(e.value)


def test_role_rank():
    assert auth.has_role({"role": "admin"}, "doctor")
    assert auth.has_role({"role": "doctor"}, "doctor")
    assert not auth.has_role({"role": "doctor"}, "admin")
    assert not auth.has_role(None, "doctor")


def test_auth_disabled_by_default(monkeypatch):
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    assert auth.auth_enabled() is False


# ── HTTP 层 ────────────────────────────────────────────────────────────────
def test_login_and_protected_route(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "test-secret")

    r = client.post("/api/login", json={"username": "doctor", "password": "demo1234"})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "doctor" and body["auth_enabled"] is True
    tok = body["token"]

    # 无 token → 401
    assert client.post("/api/predict_case", json={"case": "case1_high_malignant"}).status_code == 401
    # 有 token → 200
    ok = client.post("/api/predict_case", json={"case": "case1_high_malignant"},
                     headers={"Authorization": f"Bearer {tok}"})
    assert ok.status_code == 200


def test_login_wrong_password(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "1")
    r = client.post("/api/login", json={"username": "doctor", "password": "nope"})
    assert r.status_code == 401


def test_audit_accessible_to_any_logged_in_role(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "1")
    tok = client.post("/api/login", json={"username": "doctor", "password": "demo1234"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/audit", headers=h).status_code == 200      # doctor 也能看
    # 换成 admin
    atok = client.post("/api/login", json={"username": "admin", "password": "admin1234"}).json()["token"]
    assert client.get("/api/audit", headers={"Authorization": f"Bearer {atok}"}).status_code == 200


def test_open_routes_stay_open(client, monkeypatch):
    """健康检查、病例列表、切片这些读接口不该被挡住——演示要能先打开页面。"""
    monkeypatch.setenv("AUTH_ENABLED", "1")
    assert client.get("/api/healthz").status_code == 200
    assert client.get("/api/cases").status_code == 200
    assert client.get("/api/case/case1_high_malignant/slice?t=0&z=8").status_code == 200
