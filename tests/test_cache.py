# -*- coding: utf-8 -*-
"""Redis 缓存层单测：不依赖真实 Redis 实例，验证退化与编解码逻辑。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import cache  # noqa: E402


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert cache.enabled() is False
    assert cache.describe() == "none"
    assert cache.get_json("k") is None
    assert cache.set_json("k", {"a": 1}) is False


def test_describe_masks_password(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://:s3cret@192.168.0.28:6379/2")
    assert cache.enabled() is True
    d = cache.describe()
    assert d == "redis:192.168.0.28:6379/2"
    assert "s3cret" not in d


def test_roundtrip_with_fake_call(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://:pw@127.0.0.1:6379/0")
    store = {}

    def fake(*args):
        if args[0] == "PING":
            return "PONG"
        if args[0] == "SETEX":
            store[args[1]] = args[3]
            return "OK"
        if args[0] == "GET":
            return store.get(args[1])
        if args[0] == "DEL":
            return 1 if store.pop(args[1], None) is not None else 0
        raise AssertionError(args)

    monkeypatch.setattr(cache, "_call", fake)
    assert cache.ping() is True
    assert cache.set_json("k", {"a": 1, "b": "中文"}) is True
    assert cache.get_json("k") == {"a": 1, "b": "中文"}
    assert cache.delete("k") is True
    assert cache.get_json("k") is None


def test_bad_reply_is_treated_as_miss(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setattr(cache, "_call", lambda *a: "not-json")
    assert cache.get_json("k") is None
    monkeypatch.setattr(cache, "_call", lambda *a: None)
    assert cache.set_json("k", {"a": 1}) is False
