# -*- coding: utf-8 -*-
"""肺影随访 · 决策层（纯逻辑，零依赖）

**这个文件不 import torch、不 import numpy**，任何 Python 3.8+ 环境都能直接跑，
所以服务端（没有 torch 的容器）只依赖这里，模型本体走 model/lung.onnx。

设计上把"临床规则"和"模型推理"分开，是因为两者的变更节奏完全不同：
规则要随医院指南调，模型要随数据重训；混在一个文件里，每次调阈值都得重新打镜像。
"""
from __future__ import annotations

# 低 / 中 / 高三档切点。两个数来自团队对 NLST 随访节奏的回溯统计，
# 作为配置项开放给医院按本地指南覆盖（见 ServiceConfig.thr）。
THR = (0.15, 0.65)

# 三档对应的复查间隔（月）与分层标签
INTERVAL = {"high": 3, "mid": 6, "low": 12}
TIER_CN = {"high": "高危", "mid": "中危", "low": "低危", "recheck_by_radiologist": "建议人工复核"}


def triage(p_cal: float, lo: float, hi: float, thr: tuple = THR):
    """校准概率 -> (随访间隔月, 分层)。

    拒识只针对**高危阈值**：区间跨过 0.65 说明"到底 3 个月还是 6 个月"摇摆，转人工；
    跨过 0.15 则往安全侧降一档给 6 个月，不转人工。

    实测（390 例 OOF，见 tools/verify_metrics.py）：
        两条阈值都拒 -> 转人工 42.3%，临床不可用
        只拒高危边界 -> 12.3%，且被拒的 48 例里 34 例为恶性（71%），确实挑出了难例
    """
    if lo < thr[1] < hi:
        return None, "recheck_by_radiologist"
    if p_cal >= thr[1]:
        return 3, "high"
    if p_cal >= thr[0]:
        return 6, "mid"
    if lo < thr[0] < hi:                    # 低边界跨了：宁多查一次
        return 6, "mid"
    return 12, "low"


def reason_text(tier: str, p_cal: float, lo: float, hi: float) -> str:
    """给报告用的一句话依据。模板化输出，避免大模型自由发挥。"""
    if tier == "recheck_by_radiologist":
        return (f"模型风险值 {p_cal:.2f}（区间 {lo:.2f}–{hi:.2f}）跨越高危决策阈值，"
                f"结论不稳定，建议影像科医师复核后确定随访间隔。")
    band = {"high": "高危", "mid": "中危", "low": "低危"}[tier]
    months = INTERVAL[tier]
    return f"模型风险值 {p_cal:.2f}（区间 {lo:.2f}–{hi:.2f}），处于{band}，建议 {months} 个月后复查。"


def triage_cn(tier: str) -> str:
    """分层的中文名，给前端直接用。"""
    return TIER_CN.get(tier, tier)
