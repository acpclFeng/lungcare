"""核对 docs/API.md 里写的字段和接口真实返回是否一致。

为什么要有：文档里的 JSON 是手写的，代码改了以后没人会记得同步。
这个脚本把「文档承诺的字段」抽出来，逐个打到真实接口上验证。

注意：第 8 个接口（补录径线）必然会写一条记录，跑完请执行
`python tools/reset_demo.py` 把演示数据恢复干净。

用法：
    python tools/verify_api_docs.py            # 用 TestClient，不需要起服务
    python tools/verify_api_docs.py --live http://127.0.0.1:8099   # 打到运行中的服务

退出码 0 = 全部对上；1 = 有字段缺失（会列出缺哪些）。
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 文档承诺的字段（键路径用 . 分隔，列表用 [] 表示取第 0 个元素）
EXPECTED = {
    "GET /api/healthz": ["ok", "backend", "model", "report"],
    "GET /api/cases": ["cases[]", "cases[].case", "cases[].pid",
                       "cases[].p_cal", "cases[].tier", "cases[].label"],
    "POST /api/predict_case": [
        "patient_id", "p_cal", "lo", "hi", "tier",
        "interval_months", "reason", "p_views", "model", "demo",
    ],
    "POST /api/report": ["report_text", "version", "demo", "source"],
    "GET /api/stats": ["total", "tiers", "avg_p_cal"],
    "GET /api/nodule/{c}": ["summary", "records", "narrative", "plan_months"],
    "GET /api/nodule/{c}#summary": [
        "vdt_days", "rate_mm_year", "state", "state_cn",
        "next_exam", "overdue_days", "d0", "d1", "days",
    ],
    "POST /api/nodule/{c}/followups": ["summary", "records"],
    "GET /api/audit": ["items"],
    "GET /api/me": ["username", "role"],
}


def dig(obj, path):
    cur = obj
    for part in path.split("."):
        if part.endswith("[]"):
            cur = cur.get(part[:-2]) if isinstance(cur, dict) else None
            if not isinstance(cur, list) or not cur:
                return False
            cur = cur[0]
            continue
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


class Live:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, path, body):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8"))


def main(argv):
    if "--live" in argv:
        base = argv[argv.index("--live") + 1]
        cli = Live(base)
        get, post = cli.get, cli.post
        mode = f"live {base}"
    else:
        from fastapi.testclient import TestClient

        from api.main import app

        c = TestClient(app)

        def get(p):
            r = c.get(p)
            r.raise_for_status()
            return r.json()

        def post(p, b):
            r = c.post(p, json=b)
            r.raise_for_status()
            return r.json()

        mode = "TestClient"

    case = "case1_high_malignant"
    calls = {
        "GET /api/healthz": lambda: get("/api/healthz"),
        "GET /api/cases": lambda: get("/api/cases"),
        "POST /api/predict_case": lambda: post("/api/predict_case", {"case": case}),
        "POST /api/report": lambda: post("/api/report", {"patient_id": "NLST-105742"}),
        "GET /api/stats": lambda: get("/api/stats"),
        "GET /api/nodule/{c}": lambda: get(f"/api/nodule/{case}"),
        "POST /api/nodule/{c}/followups": lambda: post(
            f"/api/nodule/{case}/followups",
            {"exam_date": "2026-12-01", "diameter_mm": 21.0, "reader": "文档校验"},
        ),
        "GET /api/audit": lambda: get("/api/audit?limit=5"),
        "GET /api/me": lambda: get("/api/me"),
    }

    print(f"校验模式：{mode}")
    bad = 0
    for name, fn in calls.items():
        try:
            data = fn()
        except Exception as exc:  # noqa: BLE001
            print(f"  [FAIL] {name}: 调用失败 {exc}")
            bad += 1
            continue
        keys = EXPECTED.get(name, [])
        missing = [k for k in keys if not dig(data, k)]
        if missing:
            print(f"  [FAIL] {name}: 缺字段 {missing}")
            bad += 1
        else:
            print(f"  [ OK ] {name}: {len(keys)} 个字段齐全")

    # nodule 的 summary 子字段单列一层（上面只校验了 summary 这个键存在）
    try:
        summary = calls["GET /api/nodule/{c}"]().get("summary") or {}
        keys = EXPECTED["GET /api/nodule/{c}#summary"]
        missing = [k for k in keys if k not in summary]
        if missing:
            print(f"  [FAIL] summary 子字段: 缺 {missing}")
            bad += 1
        else:
            print(f"  [ OK ] summary 子字段: {len(keys)} 个字段齐全")
    except Exception as exc:  # noqa: BLE001
        print(f"  [FAIL] summary 子字段: {exc}")
        bad += 1

    print("\n结论：", "全部与文档一致" if bad == 0 else f"{bad} 处不一致，需要改文档或改代码")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
