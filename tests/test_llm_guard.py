# -*- coding: utf-8 -*-
"""报告生成的两条安全约束：不编造数字、结构必须是三段式。

大模型最危险的失败不是报错，而是「看起来很正常地编了一个数」。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import llm  # noqa: E402

PAYLOAD = {
    "patient_id": "NLST-105742",
    "risk": 0.941,
    "ci_low": 0.869,
    "ci_high": 1.0,
    "tier": "高危",
    "interval_months": 3,
}


def test_allowed_numbers_accepts_rounded_forms():
    allowed = llm.allowed_numbers(PAYLOAD)
    # 报告里写 0.94 / 0.941 / 1.00 都应该算"输入里有的数"
    for s in ("0.94", "0.941", "1.0", "1.00", "3"):
        assert s in allowed, s


def test_detects_invented_numbers():
    allowed = llm.allowed_numbers(PAYLOAD)
    text = "影像所见：风险 0.94。建议：3 个月后复查，五年生存率 68%。"
    assert llm.numbers_not_in(text, allowed) == ["68"]


def test_clean_text_passes():
    allowed = llm.allowed_numbers(PAYLOAD)
    text = "影像所见：风险 0.94（区间 0.87–1.00）。建议：3 个月后复查。"
    assert llm.numbers_not_in(text, allowed) == []


def test_not_enabled_without_config(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert not llm.enabled()
    assert llm.describe() == "template"
