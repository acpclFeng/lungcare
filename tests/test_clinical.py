"""临床判读层的单元测试：VDT 数学、判读阈值、状态机、复查日期。"""

from datetime import date

import pytest

from api.clinical import (
    add_months,
    diameter_rate,
    growth_label,
    narrate,
    summarize,
    volume_mm3,
    vdt,
)


def _rec(d, mm, reader="张医生"):
    return {"exam_date": d, "diameter_mm": mm, "reader": reader}


# ── 体积与 VDT ──────────────────────────────────────────────────────────────
def test_volume_of_10mm():
    # 半径 5mm 的球：4/3π·125 ≈ 523.6
    assert volume_mm3(10) == pytest.approx(523.5987, abs=1e-3)


def test_vdt_is_exact_when_volume_doubles():
    """体积正好翻倍时，VDT 必须等于间隔天数——这是定义的直接推论。"""
    d0 = 10.0
    d1 = d0 * 2 ** (1 / 3)
    assert vdt(d0, d1, 400) == pytest.approx(400.0, abs=1e-6)


def test_vdt_scales_with_interval():
    d0, d1 = 8.0, 10.0
    a = vdt(d0, d1, 180)
    b = vdt(d0, d1, 360)
    assert b == pytest.approx(2 * a)


def test_vdt_none_when_shrinking():
    assert vdt(12.0, 10.0, 365) is None


def test_vdt_none_when_flat():
    assert vdt(10.0, 10.0, 365) is None


def test_vdt_none_on_bad_input():
    assert vdt(None, 10, 365) is None
    assert vdt(10, None, 365) is None
    assert vdt(10, 12, 0) is None


def test_diameter_rate_per_year():
    # 10mm 在 365 天内长到 12mm → 每年 +2mm
    assert diameter_rate(10, 12, 365) == pytest.approx(2.0)


# ── 判读标签 ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "days,expected",
    [(200, "growing"), (399, "growing"), (450, "indeterminate"),
     (600, "indeterminate"), (601, "stable"), (900, "stable")],
)
def test_growth_label_by_vdt(days, expected):
    assert growth_label(days) == expected


def test_growth_label_shrink_by_rate():
    assert growth_label(None, -2.0) == "shrinking"


def test_growth_label_slow_growth_by_rate():
    # VDT 无定义（增长极慢被四舍五入成不变）但年增长超阈值 → 仍判生长
    assert growth_label(None, 2.0) == "growing"


# ── 日期 ────────────────────────────────────────────────────────────────────
def test_add_months_handles_short_month():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)


def test_add_months_crosses_year():
    assert add_months(date(2026, 12, 15), 3) == date(2027, 3, 15)


def test_add_months_leap_year():
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)


# ── 状态机 ──────────────────────────────────────────────────────────────────
def test_state_growing():
    s = summarize([_rec("2024-01-01", 8.0), _rec("2025-01-01", 12.0)], plan_months=3,
                  today=date(2025, 2, 1))
    assert s["state"] == "growing"
    assert s["growth"] == "growing"
    assert s["vdt_days"] is not None


def test_state_shrinking():
    s = summarize([_rec("2024-01-01", 14.0), _rec("2025-01-01", 9.0)], plan_months=6,
                  today=date(2025, 2, 1))
    assert s["state"] == "shrinking"
    assert s["vdt_days"] is None


def test_state_stable():
    s = summarize([_rec("2020-01-01", 6.0), _rec("2024-01-01", 6.2)], plan_months=12,
                  today=date(2024, 3, 1))
    assert s["state"] == "stable"


def test_state_indeterminate_in_grey_zone():
    """VDT ≈ 531 天落在 400~600 灰区，既不能报稳定也不能报生长。"""
    s = summarize([_rec("2025-10-26", 26.0), _rec("2026-09-20", 30.0)],
                  plan_months=6, today=date(2026, 10, 1))
    assert s["growth"] == "indeterminate"
    assert s["state"] == "indeterminate"
    assert 400 < s["vdt_days"] < 600


def test_state_lost_when_overdue():
    # 2020-01-01 之后 12 个月该复查，今天已过去一年半 → 失访
    s = summarize([_rec("2020-01-01", 6.0)], plan_months=12, today=date(2022, 6, 1))
    assert s["state"] == "lost"
    assert s["overdue_days"] > 90


def test_growing_beats_lost():
    """生长中的结节不因逾期而降级为失访——风险优先。"""
    s = summarize([_rec("2023-01-01", 8.0), _rec("2024-01-01", 14.0)], plan_months=3,
                  today=date(2026, 1, 1))
    assert s["state"] == "growing"


def test_state_new_without_records():
    s = summarize([], plan_months=3, today=date(2026, 1, 1))
    assert s["state"] == "new"
    assert s["n_records"] == 0
    assert s["next_exam"] is None


def test_summarize_reports_next_exam():
    s = summarize([_rec("2026-01-15", 9.0)], plan_months=6, today=date(2026, 2, 1))
    assert s["next_exam"] == "2026-07-15"
    assert s["overdue_days"] == 0


def test_narrate_mentions_numbers():
    # 2025-01-01 → 2026-01-01 恰好 365 天（跨过 2024 闰年会把间隔算成 366）
    s = summarize([_rec("2025-01-01", 8.0), _rec("2026-01-01", 12.0)],
                  plan_months=3, today=date(2026, 2, 1))
    text = narrate(s)
    assert "365 天" in text
    assert "mm" in text


def test_narrate_without_records():
    assert "尚无" in narrate(summarize([], today=date(2026, 1, 1)))


# ── 多读者一致性 ────────────────────────────────────────────────────────────
def test_same_day_two_readers_are_averaged():
    from api.clinical import collapse_same_day

    recs = [
        {"exam_date": "2026-01-01", "diameter_mm": 10.0, "reader": "甲"},
        {"exam_date": "2026-01-01", "diameter_mm": 14.0, "reader": "乙"},
        {"exam_date": "2026-06-01", "diameter_mm": 16.0, "reader": "甲"},
    ]
    out = collapse_same_day(recs)
    assert len(out) == 2
    assert out[0]["diameter_mm"] == 12.0
    assert out[0]["n_readers"] == 2
    assert out[0]["readers"] == ["甲", "乙"]


def test_same_day_merge_feeds_vdt():
    """合并后的均值要真的进入 VDT，而不是被静默丢掉。"""
    from api.clinical import summarize

    recs = [
        {"exam_date": "2025-01-01", "diameter_mm": 10.0, "reader": "甲"},
        {"exam_date": "2026-01-01", "diameter_mm": 12.0, "reader": "甲"},
        {"exam_date": "2026-01-01", "diameter_mm": 13.6, "reader": "乙"},
    ]
    s = summarize(recs, plan_months=12, today=date(2026, 1, 2))
    assert s["d1"] == 12.8          # (12.0 + 13.6) / 2
    assert s["d0"] == 10.0
    assert s["vdt_days"] is not None


def test_single_record_same_day_unaffected():
    from api.clinical import collapse_same_day

    recs = [{"exam_date": "2026-01-01", "diameter_mm": 9.5, "reader": "甲"}]
    out = collapse_same_day(recs)
    assert out[0]["diameter_mm"] == 9.5
    assert "n_readers" not in out[0]
