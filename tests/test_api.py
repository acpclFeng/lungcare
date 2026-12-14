# -*- coding: utf-8 -*-
"""服务层端点测试：用 TestClient 打真接口，stub 后端无需模型文件。"""
import os
import sys
import tempfile

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("INFER_BACKEND", "stub")
os.environ["DATABASE_URL"] = os.path.join(tempfile.mkdtemp(prefix="lungcare-test-"), "t.db")

from api import main  # noqa: E402

CASE = "case1_high_malignant"


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


def test_health(client):
    d = client.get("/api/healthz").json()
    assert d["ok"] is True


def test_cases_listed(client):
    d = client.get("/api/cases").json()
    assert len(d["cases"]) >= 5
    assert {c["case"] for c in d["cases"]} >= {CASE}


def test_predict_case_returns_calibrated_interval(client):
    d = client.post("/api/predict_case", json={"case": CASE}).json()
    assert 0.0 <= d["lo"] <= d["p_cal"] <= d["hi"] <= 1.0
    assert len(d["p_views"]) == 18
    assert d["interval_months"] in (3, 6, 12) or d["tier"] == "recheck_by_radiologist"


def test_nodule_view_seeds_demo_records(client):
    d = client.get(f"/api/nodule/{CASE}").json()
    assert d["seed_source"] == "demo"          # 演示径线必须能被前端标出来
    assert [r["exam_date"] for r in d["records"]] == sorted(
        r["exam_date"] for r in d["records"])
    assert d["summary"]["vdt_days"] is not None
    assert d["narrative"]


def test_nodule_unknown_case_404(client):
    assert client.get("/api/nodule/no_such_case").status_code == 404


def test_add_followup_recomputes(client):
    before = client.get(f"/api/nodule/{CASE}").json()
    r = client.post(f"/api/nodule/{CASE}/followups",
                    json={"exam_date": "2026-12-01", "diameter_mm": 24.0})
    assert r.status_code == 200
    after = r.json()
    assert len(after["records"]) == len(before["records"]) + 1
    assert after["summary"]["d1"] == 24.0
    # 追加一次更大的测量，VDT 应当变短（长快了）
    assert after["summary"]["vdt_days"] <= before["summary"]["vdt_days"]


@pytest.mark.parametrize("payload", [
    {"exam_date": "2026/12/01", "diameter_mm": 10.0},   # 日期格式
    {"exam_date": "2026-12-01", "diameter_mm": 0.0},    # 直径越界
    {"exam_date": "2026-12-01", "diameter_mm": 500.0},  # 直径越界
])
def test_add_followup_rejects_bad_input(client, payload):
    assert client.post(f"/api/nodule/{CASE}/followups", json=payload).status_code == 422


# ── CSV 导出与审计 ──────────────────────────────────────────────────────────
def test_export_csv_summary(client):
    r = client.get("/api/nodules/export.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")          # 带 BOM，Excel 直接打开不乱码
    assert text.startswith("病例,患者ID,年龄,性别")
    lines = [ln for ln in text.strip().splitlines() if ln]
    assert len(lines) >= 6                        # 表头 + 至少 5 个病例
    assert "VDT天" in lines[0]


def test_export_csv_records_has_delta_column(client):
    r = client.get("/api/nodules/export.csv?kind=records")
    text = r.content.decode("utf-8-sig")
    assert text.startswith("病例,患者ID,检查日期,结节直径mm,较上次mm")
    assert "case1_high_malignant" in text


def test_csv_escapes_commas_and_quotes(client):
    from api.main import _csv_escape
    assert _csv_escape('a,b') == '"a,b"'
    assert _csv_escape('say "hi"') == '"say ""hi"""'
    assert _csv_escape(None) == ""


def test_audit_records_predict_and_followup(client):
    client.post("/api/predict_case", json={"case": CASE})
    client.post(f"/api/nodule/{CASE}/followups",
                json={"exam_date": "2026-12-02", "diameter_mm": 23.0, "reader": "李医生"})
    items = client.get("/api/audit?limit=20").json()["items"]
    actions = {a["action"] for a in items}
    assert {"predict", "followup"} <= actions
    assert any(a["subject"] == CASE for a in items)
    assert all(a["ts"] for a in items)


def test_audit_swallows_db_errors(monkeypatch):
    """审计写库失败只能在内部吞掉，它是旁路，不能把主流程带崩。"""
    import api.main as m

    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(m, "get_conn", boom)
    m.audit("predict", CASE, "should not raise")   # 不抛异常即通过


def test_audit_filters_by_action_and_patient(client):
    client.post("/api/predict_case", json={"case": CASE})
    client.post(f"/api/nodule/{CASE}/followups",
                json={"exam_date": "2026-12-03", "diameter_mm": 24.0, "reader": "王医生"})
    r = client.get("/api/audit?action=followup").json()
    assert r["items"] and all(a["action"] == "followup" for a in r["items"])
    assert "followup" in r["actions"]
    # 按患者编号模糊筛选：CASE 是 case1_high_malignant，detail 里有患者 ID 更好找
    pid = client.get("/api/cases").json()["cases"][0]["pid"]
    rs = client.get(f"/api/audit?patient={pid}").json()
    assert isinstance(rs["items"], list)
    # 无匹配时不报错、返回空
    assert client.get("/api/audit?patient=__nope__").json()["items"] == []

def test_cohort_lists_all_cases_with_counts(client):
    d = client.get("/api/cohort").json()
    assert d["counts"]["total"] == len(d["items"])
    assert d["counts"]["total"] >= 5
    first = d["items"][0]
    for k in ("case", "patient_id", "p_cal", "tier", "state_cn", "vdt_days",
              "next_exam", "overdue_days"):
        assert k in first
    # 逾期病例排最前
    ods = [r["overdue_days"] for r in d["items"]]
    assert ods == sorted(ods, reverse=True)


def test_cohort_import_csv(client):
    csv = ("patient_id,exam_date,diameter_mm,reader\n"
           "NLST-105742,2026-04-01,21.0,张医生\n"
           "CLN-9001,2025-02-01,6.0,李医生\n"
           "CLN-9001,2026-02-01,7.0,李医生\n"
           "BAD,xxx,abc,王\n")
    r = client.post("/api/cohort/import",
                    files={"file": ("t.csv", csv.encode("utf-8"), "text/csv")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["imported"] == 3 and d["patients"] == 2
    assert len(d["errors"]) == 1 and d["errors"][0]["line"] == 5
    n = client.get("/api/nodule/m_cln-9001").json()
    assert n["summary"]["n_records"] == 2
    assert n["summary"]["vdt_days"] is not None


def test_cohort_template_download(client):
    r = client.get("/api/cohort/import.csv")
    assert r.status_code == 200
    assert "patient_id" in r.text and "exam_date" in r.text


def test_mysql_row_supports_int_and_name_access():
    """RDS 走 pymysql DictCursor，行对象包装后要同时支持 row[0] 与 row["col"]。"""
    row = main._Row({"count": 5, "name": "x"})
    assert row[0] == 5 and row["count"] == 5
    assert row[1] == "x" and row["name"] == "x"


def test_healthz_reports_cache(client):
    d = client.get("/api/healthz").json()
    assert "cache" in d


def test_case_import_overwrite_and_delete(client):
    npz = (main.CASES_DIR / f"{CASE}.npz").read_bytes()
    files = {"file": ("t.npz", npz, "application/octet-stream")}
    data = {"patient_id": "TESTUPLOAD", "age": "60", "sex": "男", "lesion_mm": "10"}
    r = client.post("/api/cases/import", files=files, data=data)
    assert r.status_code == 200, r.text
    case = r.json()["case"]
    try:
        r2 = client.post("/api/cases/import", files=files, data=data)
        assert r2.status_code == 409
        r3 = client.post("/api/cases/import", files=files,
                         data={**data, "overwrite": "true"})
        assert r3.status_code == 200, r3.text
        assert r3.json()["overwritten"] is True
        assert client.delete(f"/api/cases/{CASE}").status_code == 403
        r4 = client.delete(f"/api/cases/{case}")
        assert r4.status_code == 200
        ids = {c["case"] for c in client.get("/api/cases").json()["cases"]}
        assert case not in ids
    finally:
        nf = main.CASES_DIR / f"{case}.npz"
        if nf.exists():
            nf.unlink()
        items = [it for it in main._all_cases() if it.get("case") != case]
        mf = main.CASES_DIR / "manifest.json"
        mf.write_text(__import__("json").dumps(items, ensure_ascii=False, indent=2),
                      encoding="utf-8")


def test_predict_case_rejects_path_traversal(client):
    r = client.post("/api/predict_case", json={"case": "../manifest"})
    assert r.status_code == 400


def test_followup_on_unknown_case_404(client):
    r = client.post("/api/nodule/no_such_case/followups",
                    json={"exam_date": "2026-01-01", "diameter_mm": 5.0})
    assert r.status_code == 404


def test_cohort_import_rejects_bad_date(client):
    csv = ("patient_id,exam_date,diameter_mm,reader\n"
           "BAD-DATE,2026-13-40,5.0,张医生\n")
    r = client.post("/api/cohort/import",
                    files={"file": ("t.csv", csv.encode("utf-8"), "text/csv")})
    assert r.status_code == 200
    d = r.json()
    assert d["imported"] == 0 and len(d["errors"]) == 1
    assert "exam_date" in d["errors"][0]["reason"]


def test_export_csv_includes_csv_imported_case(client):
    r = client.get("/api/nodules/export.csv?kind=summary")
    assert r.status_code == 200
    assert "CLN-9001" in r.text
    assert "m_cln-9001" in r.text
