# -*- coding: utf-8 -*-
"""可选的 Redis 缓存层（华为云 DCS Redis，或任何 Redis 兼容服务）。

设计目标只有一条：**绝不因为缓存挂了而把服务弄挂**。

    * 未配置 `REDIS_URL` 时所有函数立即返回，等价于没有缓存（本地/离线演示照常）。
    * 只依赖标准库：用最小 RESP 协议直连，不额外引入 redis-py，容器少一个依赖。
    * 连接超时 / 鉴权失败 / 协议异常一律按 cache miss 处理，并只告警一次，
      缓存是加速器，不是正确性的一部分。
    * 不记录密码：`describe()` 只暴露 scheme://host:port/db，用于 /api/healthz。

支持的 URL 形式：redis://[:password@]host:port[/db]（也接受 rediss:// 当普通 TCP 处理）。
"""
from __future__ import annotations

import json
import os
import socket
from urllib.parse import unquote, urlparse

_TIMEOUT = 1.5
_WARNED: set[str] = set()


def redis_url() -> str:
    return os.getenv("REDIS_URL", "").strip()


def enabled() -> bool:
    return bool(redis_url())


def describe() -> str:
    """给 /api/healthz 用的安全描述，不含口令。"""
    url = redis_url()
    if not url:
        return "none"
    p = urlparse(url)
    db = (p.path or "/0").lstrip("/") or "0"
    return f"redis:{p.hostname}:{p.port or 6379}/{db}"


def _parse():
    p = urlparse(redis_url())
    if not p.hostname:
        raise ValueError("REDIS_URL 缺少主机名")
    return (
        p.hostname,
        int(p.port or 6379),
        unquote(p.username or ""),
        unquote(p.password or ""),
        int((p.path or "/0").lstrip("/") or 0),
    )


def _warn_once(msg: str) -> None:
    if msg in _WARNED:
        return
    _WARNED.add(msg)
    print(f"[cache] {msg}（后续同类错误不再刷屏）")


def _send(sock: socket.socket, *args) -> None:
    parts = [f"*{len(args)}\r\n".encode()]
    for a in args:
        b = a if isinstance(a, bytes) else str(a).encode("utf-8")
        parts.append(f"${len(b)}\r\n".encode() + b + b"\r\n")
    sock.sendall(b"".join(parts))


def _read(f) -> object:
    line = f.readline()
    if not line:
        raise ConnectionError("连接被对端关闭")
    kind, rest = line[:1], line[1:].rstrip(b"\r\n")
    if kind == b"+":
        return rest.decode("utf-8", "replace")
    if kind == b"-":
        raise RuntimeError(rest.decode("utf-8", "replace"))
    if kind == b":":
        return int(rest)
    if kind == b"$":
        n = int(rest)
        if n < 0:
            return None
        data = f.read(n + 2)
        return data[:n]
    raise RuntimeError(f"无法解析的 RESP 回复: {line[:40]!r}")


def _call(*args) -> object:
    """执行一条 Redis 命令；未配置或任何失败都返回 None。"""
    if not enabled():
        return None
    try:
        host, port, user, password, db = _parse()
        sock = socket.create_connection((host, port), timeout=_TIMEOUT)
        sock.settimeout(_TIMEOUT)
        f = sock.makefile("rb")
        try:
            if password:
                _send(sock, "AUTH", user, password) if user else _send(sock, "AUTH", password)
                _read(f)
            if db:
                _send(sock, "SELECT", db)
                _read(f)
            _send(sock, *args)
            return _read(f)
        finally:
            try:
                f.close()
            finally:
                sock.close()
    except Exception as exc:  # noqa: BLE001 缓存失败不影响主流程
        _warn_once(f"Redis 不可用，按 cache miss 处理：{type(exc).__name__}: {exc}")
        return None


def ping() -> bool:
    return _call("PING") == "PONG"


def get_json(key: str):
    raw = _call("GET", key)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if not isinstance(raw, str):
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def set_json(key: str, value, ttl: int = 604800) -> bool:
    try:
        blob = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return False
    return _call("SETEX", key, max(int(ttl), 1), blob) == "OK"


def delete(key: str) -> bool:
    return _call("DEL", key) not in (None, 0)
