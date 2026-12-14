"""最小可用的 RBAC + JWT（只用标准库，不引第三方依赖）。

为什么自己写而不是上 pyjwt：这个项目的卖点是「决策层可被单独审查」，
鉴权同理，HS256 就三行数学（base64url + HMAC-SHA256），引一个包反而让人
没法一眼看完。真上生产该换 RS256 + 密钥轮转，这里先把角色边界立起来。

开关：`AUTH_ENABLED=1` 才生效。默认关闭，因为竞赛演示要一键跑起来；
答辩时把开关打开，说明「同一份代码加了鉴权就是院内版」。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

DEFAULT_TTL = 8 * 3600  # 一个班次

# 角色：doctor 能推理/写随访/导出；admin 额外能读审计
ROLE_RANK = {"doctor": 1, "admin": 2}


def auth_enabled() -> bool:
    """每次调用都读环境变量，便于测试与运行时切换，而不是在 import 时定死。"""
    return os.getenv("AUTH_ENABLED", "0").strip() in ("1", "true", "True", "yes")


def _secret() -> bytes:
    return os.getenv("JWT_SECRET", "dev-only-change-me").encode("utf-8")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def hash_password(password: str, salt: str | None = None) -> str:
    """PBKDF2-HMAC-SHA256，20 万轮。返回 `pbkdf2$迭代$盐$哈希`。"""
    salt = salt or secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2$200000${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters))
    return hmac.compare_digest(dk.hex(), digest)


def issue_token(username: str, role: str, ttl: int = DEFAULT_TTL) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    payload = {"sub": username, "role": role, "iat": now, "exp": now + ttl}
    seg = f"{_b64e(json.dumps(header, separators=(',', ':')).encode())}." \
          f"{_b64e(json.dumps(payload, separators=(',', ':')).encode())}"
    sig = hmac.new(_secret(), seg.encode("ascii"), hashlib.sha256).digest()
    return f"{seg}.{_b64e(sig)}"


class TokenError(Exception):
    """token 缺失 / 签名不符 / 过期，统一抛这个，由调用方映射成 401。"""


def decode_token(token: str) -> dict:
    try:
        head, body, sig = token.split(".")
    except ValueError:
        raise TokenError("格式错误") from None
    try:
        expect = _b64e(hmac.new(_secret(), f"{head}.{body}".encode("ascii"), hashlib.sha256).digest())
    except UnicodeEncodeError:
        raise TokenError("格式错误") from None
    if not hmac.compare_digest(expect, sig):
        raise TokenError("签名不符")
    try:
        header = json.loads(_b64d(head))
        payload = json.loads(_b64d(body))
    except Exception:
        raise TokenError("载荷损坏") from None
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise TokenError("不支持的签名算法")
    try:
        exp = int(payload.get("exp", 0))
    except (TypeError, ValueError):
        raise TokenError("载荷损坏") from None
    if exp < int(time.time()):
        raise TokenError("已过期")
    return payload


def has_role(user: dict | None, need: str = "doctor") -> bool:
    if user is None:
        return False
    return ROLE_RANK.get(str(user.get("role")), 0) >= ROLE_RANK.get(need, 1)
