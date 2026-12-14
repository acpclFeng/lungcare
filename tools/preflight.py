"""投稿前自检：把「能自动查的」一次性过一遍，不能自动查的列成人工项。

用法：
    python tools/preflight.py             # 只查文件/文档/仓库
    python tools/preflight.py --url http://115.175.72.194:8098  # 顺带查线上健康状态

设计原则：只报事实，不替你交差—— FAIL 项的修复方法写在输出里。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DELIVERY = ROOT.parent / "交付"
DOCX = DELIVERY / "【赛题1-模板1】初赛-杭州电子科技大学-EWBOOM-林祺铭.docx"

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str) -> None:
    results.append((ok, name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} — {detail}")


def docx_check() -> None:
    """字数上限与占位符（模板里的【待填】/【待补】）。"""
    from docx import Document

    if not DOCX.exists():
        check(False, "docx 存在", f"找不到 {DOCX}")
        return
    d = Document(str(DOCX))
    txt: list[str] = []
    for t in d.tables:
        for row in t.rows:
            seen: set[str] = set()
            for c in row.cells:
                key = c._tc.getroottree().getpath(c._tc)
                if key in seen:
                    continue
                seen.add(key)
                txt += [p.text.strip() for p in c.paragraphs if p.text.strip()]

    def section(start: str, stop: str) -> tuple[int, int]:
        i = next((k for k, x in enumerate(txt) if x.startswith(start)), None)
        j = next((k for k, x in enumerate(txt) if i is not None and k > i and x.startswith(stop)), None)
        if i is None or j is None:
            return -1, -1
        body = sum(len(re.sub(r"\s", "", x)) for x in txt[i + 1:j])
        return body, body + len(re.sub(r"\s", "", txt[i]))

    bg_body, bg_all = section("1、方案的背景和价值", "2、华为云产品在")
    hw_body, hw_all = section("2、华为云产品在", "技术方案介绍")
    check(bg_all > 0 and bg_all <= 500, "docx 背景字数 ≤ 500",
          f"含标题 {bg_all}（正文 {bg_body}）")
    check(hw_all > 0 and hw_all <= 1000, "docx 华为云字数 ≤ 1000",
          f"含标题 {hw_all}（正文 {hw_body}）")
    todo = [x for x in txt if ("【待填" in x or "【待补" in x)]
    check(not todo, "docx 无占位符", "；".join(todo) if todo else "没有【待填】/【待补】")


def repo_check() -> None:
    for rel in ("LICENSE", "README.md", "requirements.txt", "Dockerfile",
                "docs/API.md", "deploy/install.sh", "deploy/sync.ps1"):
        check((ROOT / rel).exists(), f"仓库有 {rel}", "存在" if (ROOT / rel).exists() else "缺失")

    model = ROOT / "model" / "lung.onnx"
    check(model.exists() and model.stat().st_size > 1_000_000, "模型 lung.onnx",
          f"{model.stat().st_size / 1e6:.1f} MB" if model.exists() else "缺失")

    npz = list((ROOT / "data" / "cases").glob("*.npz")) if (ROOT / "data" / "cases").exists() else []
    check(len(npz) >= 5, "演示病例 ≥ 5", f"{len(npz)} 个 npz")

    remote = subprocess.run(["git", "remote"], cwd=ROOT, capture_output=True, text=True)
    check(bool(remote.stdout.strip()), "git remote 已配", remote.stdout.strip() or "未配置（Gitee/GitHub 还没加）")
    status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True)
    check(not status.stdout.strip(), "git 工作区干净", status.stdout.strip()[:200] or "clean")

    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout
    bad = [x for x in tracked.splitlines() if x.endswith((".env", "app.db", ".pem", ".key"))]
    check(not bad, "无敏感文件入库", ", ".join(bad) if bad else "未发现 .env / app.db / 私钥")


def url_check(url: str) -> None:
    url = url.rstrip("/")
    try:
        with urllib.request.urlopen(url + "/api/healthz", timeout=8) as r:
            import json

            j = json.loads(r.read().decode("utf-8"))
        check(bool(j.get("ok")), "线上健康检查", str(j))
        check(j.get("backend") == "onnx", "线上跑真模型", f"backend={j.get('backend')}")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        check(False, "线上健康检查", f"{url} 连不上：{exc}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.getenv("LUNGCARE_URL", ""),
                    help="可选，线上地址；不给则跳过网络检查")
    args = ap.parse_args()

    docx_check()
    repo_check()
    if args.url:
        url_check(args.url)

    bad = [r for r in results if not r[0]]
    print(f"\n共 {len(results)} 项，FAIL {len(bad)} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
