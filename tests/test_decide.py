# -*- coding: utf-8 -*-
"""决策层的边界测试。

这几个数的意义：0.15 和 0.65 不是调出来的，是按 NLST 随访节奏回测选的点；
所以它们的分支必须一条一条钉死，任何"顺手改一下阈值"都会被测试拦住。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.decide import THR, INTERVAL, reason_text, triage, triage_cn  # noqa: E402


def test_thresholds_are_the_published_ones():
    assert THR == (0.15, 0.65)


def test_high_risk_gets_three_months():
    months, tier = triage(0.90, 0.85, 0.97)
    assert (months, tier) == (3, "high")
    assert INTERVAL["high"] == 3


def test_low_risk_gets_twelve_months():
    months, tier = triage(0.03, 0.00, 0.09)
    assert (months, tier) == (12, "low")


def test_mid_band_gets_six_months():
    months, tier = triage(0.40, 0.30, 0.50)
    assert (months, tier) == (6, "mid")


def test_interval_crossing_high_threshold_is_rejected():
    """区间跨过高危阈值 = 模型自己说不准，必须转人工而不是硬给 3 个月。"""
    months, tier = triage(0.80, 0.60, 0.99)
    assert months is None
    assert tier == "recheck_by_radiologist"


def test_interval_crossing_low_threshold_still_reviews():
    """跨过低阈值：宁可多查一次（放中间地带），也不放进 12 个月。"""
    months, tier = triage(0.20, 0.10, 0.30)
    assert months == 6
    assert tier == "mid"


def test_recheck_never_returns_a_visit_interval():
    """拒识分支永远不能给出随访间隔——这是安全底线。"""
    for lo, hi in [(0.0, 1.0), (0.64, 0.99), (0.0, 0.66)]:
        months, _ = triage(0.7, lo, hi)
        assert months is None


def test_reason_text_mentions_the_numbers_it_used():
    text = reason_text("high", 0.94, 0.87, 1.00)
    assert "0.94" in text
    assert "3" in text


def test_chinese_labels_cover_every_tier():
    for tier in ("high", "mid", "low", "recheck_by_radiologist"):
        assert triage_cn(tier) and triage_cn(tier) != tier
