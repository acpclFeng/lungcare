"""盘古大模型（华为云 MaaS）适配层 —— 只调用 OpenAI 兼容的 /chat/completions 协议。

设计要点（三条，都是为了答辩时说得清楚）：

1. **可降级**：环境变量没配齐时 `enabled()` 返回 False，调用方自动退回确定性模板。
   云上服务不能因为一个大模型接口挂了就整站不可用。
2. **不引入新依赖**：只用标准库 `urllib`。镜像里少一个包，就少一个装不上的理由。
3. **防编造**：模型回来后做一次"数字审计"——生成文本里出现的数字必须都能在输入 JSON 里找到，
   否则丢弃本次生成、退回模板。医学文本里编一个没算过的百分比，比生成失败严重得多。

配置（环境变量）：
    LLM_PROVIDER   none | pangu | openai     默认 none
    LLM_BASE_URL   如 https://xxx.modelarts.huaweicloud.com/v1
    LLM_API_KEY    盘古服务鉴权 Key（或 IAM token）
    LLM_MODEL      模型名，形如 pangu-xxx
    LLM_TIMEOUT    秒，默认 20
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

_PROVIDER = os.getenv("LLM_PROVIDER", "none").strip().lower()
_BASE_URL = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
_API_KEY = os.getenv("LLM_API_KEY", "").strip()
_MODEL = os.getenv("LLM_MODEL", "").strip()
_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "20") or 20)


class LLMError(RuntimeError):
    """调用失败（网络、鉴权、超时、返回格式异常）。调用方应捕获并降级。"""


def enabled() -> bool:
    return _PROVIDER in ("pangu", "openai") and bool(_BASE_URL and _API_KEY and _MODEL)


def describe() -> str:
    """给 /api/healthz 用的自述。"""
    if not enabled():
        return "template"
    return f"{_PROVIDER}:{_MODEL}"


def chat(messages: list[dict], temperature: float = 0.2, max_tokens: int = 600) -> str:
    """发一次对话补全，返回助手正文。失败抛 LLMError。"""
    if not enabled():
        raise LLMError("未配置大模型（LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL）")

    url = f"{_BASE_URL}/chat/completions"
    body = json.dumps(
        {
            "model": _MODEL,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # 401/403/429 等
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise LLMError(f"HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise LLMError(f"连接失败: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LLMError(f"返回不是 JSON: {exc}") from exc

    try:
        return payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"返回结构异常: {str(payload)[:300]}") from exc


# --------------------------------------------------------------------------- #
# 防编造：生成文本里的每个数字，都必须能在输入里找到
# --------------------------------------------------------------------------- #
_NUM = re.compile(r"\d+(?:\.\d+)?")


def numbers_not_in(text: str, allowed: set[str]) -> list[str]:
    """返回 text 中出现、但 allowed 里没有的数字（按字符串精确比对）。"""
    found = set(_NUM.findall(text))
    return sorted(found - allowed)


def allowed_numbers(obj) -> set[str]:
    """从输入 JSON 里递归收集所有数字的字符串形式。"""
    out: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)
        elif isinstance(node, bool):
            return
        elif isinstance(node, (int, float)):
            out.add(str(node))
            out.add(f"{node:g}")
            # 同时接受四舍五入到 1~3 位小数的写法，避免 0.941 与 0.94 互判为"编造"
            for nd in (1, 2, 3):
                out.add(f"{round(float(node), nd):.{nd}f}")
        elif isinstance(node, str):
            out.update(_NUM.findall(node))

    walk(obj)
    return out
