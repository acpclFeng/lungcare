"""结节纵向随访的临床判读层：体积倍增时间、生长判读、结节状态、复查计划。

分工说明：
    · 模型（ONNX）回答「这一次看起来有多像恶性」——一个概率。
    · 这一层回答「这个结节在怎么变」——基于医生录入的径线序列。
    · 两者互补。只有概率、没有变化趋势，临床上无法决定「3 个月还是 12 个月复查」；
      只有趋势、没有概率，则无法给出当下的恶性风险。方案把两件事分开做，
      是因为它们的证据强度不同：概率会被质疑校准，径线变化是医生亲手量的。

数据来源是**医生录入的径线（mm）**，不是从图像里猜出来的。
本模块不依赖 numpy / PIL，可被 api 层与测试直接引用。
"""

from __future__ import annotations

import math
from datetime import date, timedelta

# ── 判读阈值 ────────────────────────────────────────────────────────────────
# 以体积倍增时间（VDT）切分三档，参考 ATS/ACR 对实性肺结节的随访惯例。
# 400 天 ≈ 体积年增长 88%；600 天 ≈ 年增长 53%。
VDT_GROWTH_DAYS = 400.0    # VDT 小于此值：可疑恶性生长
VDT_STABLE_DAYS = 600.0    # VDT 大于此值：稳定
MM_PER_YEAR_ALERT = 1.5    # 直径年增长达到此值，同样算有意义的变化
OVERDUE_GRACE_DAYS = 90    # 超过计划复查日这么久，判为失访

SHRINK_TOLERANCE_MM = 0.5  # 小于此变化量视为测量噪声，不算缩小

STATE_CN = {
    "new": "新发现",
    "growing": "生长中",
    "indeterminate": "生长待定",
    "stable": "稳定",
    "shrinking": "缩小",
    "lost": "失访",
}
GROWTH_CN = {
    "growing": "可疑生长",
    "indeterminate": "不确定",
    "stable": "稳定",
    "shrinking": "缩小",
    "unknown": "数据不足",
}


def volume_mm3(diameter_mm: float) -> float:
    """把直径（mm）换算成球体体积（mm³）。"""
    return math.pi / 6.0 * diameter_mm ** 3


def vdt(d0: float | None, d1: float | None, days: int | None) -> float | None:
    """体积倍增时间（天）。

    返回 None 表示「没有倍增」——体积不变或缩小，此时 VDT 在数学上无定义，
    用它来判读会把「缩小」误报成「稳定」。调用方应据此走 shrinking 分支。
    """
    if not d0 or not d1 or not days or days <= 0:
        return None
    if d0 <= 0 or d1 <= 0:
        return None
    if d1 <= d0:
        return None
    ln_ratio = math.log(volume_mm3(d1) / volume_mm3(d0))
    if ln_ratio <= 0:
        return None
    return days * math.log(2.0) / ln_ratio


def diameter_rate(d0: float, d1: float, days: int) -> float:
    """直径年变化率（mm/年），用于「变化很慢但确实在长」的情形。"""
    if days <= 0:
        return 0.0
    return (d1 - d0) * 365.0 / days


def growth_label(vdt_days: float | None, rate_mm_year: float | None = None) -> str:
    """把 VDT 映射成判读标签。"""
    if vdt_days is None:
        if rate_mm_year is not None and rate_mm_year <= -SHRINK_TOLERANCE_MM:
            return "shrinking"
        return "growing" if (rate_mm_year or 0) >= MM_PER_YEAR_ALERT else "stable"
    if vdt_days < VDT_GROWTH_DAYS:
        return "growing"
    if vdt_days <= VDT_STABLE_DAYS:
        return "indeterminate"
    return "stable"


def add_months(d: date, months: int) -> date:
    """加月份，跨月长度不同时取当月最后一天（1/31 + 1 月 → 2/28）。"""
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    # 该月天数
    if m == 12:
        last = 31
    else:
        last = (date(y, m + 1, 1) - timedelta(days=1)).day
    return date(y, m, min(d.day, last))


def parse_date(s: str) -> date:
    return date.fromisoformat(str(s)[:10])


def sort_records(records: list[dict]) -> list[dict]:
    return sorted(records, key=lambda r: parse_date(r["exam_date"]))


def collapse_same_day(records: list[dict]) -> list[dict]:
    """同一天有多个医生读数时合并成一条（取均值并记录 n_readers）。

    同一次检查出现两个读数（双阅片 / 复核）很常见。如果直接拿「最后一条」算 VDT，
    等于让系统静默地选了某一位医生——这在随访里是不可接受的口径漂移。这里显式合并：
    直径取算术均值，保留读者名单，界面上就能说清「这个 VDT 是两个人读数的平均」。
    """
    if not records:
        return []
    grouped: dict[str, list[dict]] = {}
    for r in sort_records(records):
        grouped.setdefault(str(r["exam_date"]), []).append(r)

    merged: list[dict] = []
    for day in sorted(grouped, key=parse_date):
        group = grouped[day]
        if len(group) == 1:
            merged.append(dict(group[0]))
            continue
        ds = [float(g["diameter_mm"]) for g in group]
        readers = [str(g["reader"]) for g in group if g.get("reader")]
        row = dict(group[-1])
        row["diameter_mm"] = round(sum(ds) / len(ds), 2)
        row["n_readers"] = len(group)
        row["readers"] = readers
        row["source"] = "merged"
        merged.append(row)
    return merged


def latest_pair(records: list[dict]) -> tuple[dict, dict] | None:
    """取最近两次检查，用于算 VDT。不足两条返回 None。"""
    recs = collapse_same_day(records)
    if len(recs) < 2:
        return None
    return recs[-2], recs[-1]


def summarize(
    records: list[dict],
    plan_months: int | None = None,
    today: date | None = None,
) -> dict:
    """给一个结节的随访记录，算出 VDT、判读、状态与下次复查计划。

    参数
        records      医生录入的径线序列：[{exam_date, diameter_mm, reader, ...}]
        plan_months  模型给出的复查间隔（3/6/12），用于算计划日期
        today        注入当前日期，便于测试
    """
    today = today or date.today()
    recs = sort_records(records)

    out = {
        "n_records": len(recs),
        "first_date": recs[0]["exam_date"] if recs else None,
        "last_date": recs[-1]["exam_date"] if recs else None,
        "d0": None, "d1": None, "days": None,
        "vdt_days": None, "rate_mm_year": None,
        "growth": "unknown", "growth_cn": GROWTH_CN["unknown"],
        "state": "new", "state_cn": STATE_CN["new"],
        "next_exam": None, "overdue_days": 0,
        "volume_mm3": None,
    }
    if not recs:
        return out

    out["d1"] = float(recs[-1]["diameter_mm"])
    out["volume_mm3"] = round(volume_mm3(out["d1"]), 1)

    pair = latest_pair(recs)
    if pair is not None:
        prev, cur = pair
        d0, d1 = float(prev["diameter_mm"]), float(cur["diameter_mm"])
        days = (parse_date(cur["exam_date"]) - parse_date(prev["exam_date"])).days
        out.update(d0=d0, d1=d1, days=days)
        out["rate_mm_year"] = round(diameter_rate(d0, d1, days), 2) if days > 0 else None
        t = vdt(d0, d1, days)
        out["vdt_days"] = round(t, 1) if t else None
        g = growth_label(t, out["rate_mm_year"])
        out["growth"], out["growth_cn"] = g, GROWTH_CN[g]
        if g == "growing":
            out["state"] = "growing"
        elif g == "shrinking":
            out["state"] = "shrinking"
        elif g == "indeterminate":
            # VDT 落在 400~600 天的灰区：不能报“稳定”，也不能报“生长”，
            # 临床上就是「需要更近一次复查来定”，所以单列一个状态。
            out["state"] = "indeterminate"
        else:
            out["state"] = "stable"
    elif out["d1"] is not None and out["d1"] <= 30:
        out["state"] = "new"

    if plan_months and out["last_date"]:
        nxt = add_months(parse_date(out["last_date"]), int(plan_months))
        out["next_exam"] = nxt.isoformat()
        overdue = (today - nxt).days
        out["overdue_days"] = max(0, overdue)
        if overdue > OVERDUE_GRACE_DAYS and out["state"] != "growing":
            out["state"] = "lost"

    out["state_cn"] = STATE_CN[out["state"]]
    return out


def narrate(s: dict) -> str:
    """把 summarize() 的结果写成一句医生能读的话。"""
    if not s["n_records"]:
        return "尚无随访记录，无法判断生长趋势。"
    if s["vdt_days"]:
        head = (
            f"两次检查间隔 {s['days']} 天，直径 {s['d0']:.1f}→{s['d1']:.1f} mm，"
            f"体积倍增时间约 {s['vdt_days']:.0f} 天（{s['growth_cn']}）。"
        )
    elif s["n_records"] >= 2:
        head = (
            f"两次检查间隔 {s['days']} 天，直径 {s['d0']:.1f}→{s['d1']:.1f} mm，"
            f"体积未增大（{s['growth_cn']}）。"
        )
    else:
        head = f"仅一次检查（直径 {s['d1']:.1f} mm），暂无法计算倍增时间。"
    if s["next_exam"]:
        tail = f"计划复查日 {s['next_exam']}"
        if s["overdue_days"]:
            tail += f"，已逾期 {s['overdue_days']} 天"
        head += tail + "。"
    return head
