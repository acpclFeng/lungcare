# -*- coding: utf-8 -*-
"""从 NLST 纵向队列里挑 5 个演示病例，导出成 data/cases/*.npz。

挑的原则不是"哪个分数好看"，而是**覆盖四种真实结局**，让演示怎么点都有话说：
    high      → 3 个月复查
    mid       → 6 个月
    low       → 12 个月
    recheck   → 区间跨过 0.65，转人工（模型自己说不准）
    再配一个良性对照（label=0 但落在 mid/high），说明模型会误报，我们不藏

预测用的是**样本外**口径，而且**全部用 fold0 的权重**，因为服务端只带一个
model/lung.onnx（就是 fold0）。用各折自己的模型挑病例，manifest 里的 p 和服务端
跑出来的 p 会对不上，演示时数字当场打架。fold0 的患者对 fold0 模型本来也是留出的，
所以这些 p 依然是诚实的样本外结果。
"""
import json
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
REPRO = Path(os.getenv("REPRO_DIR", str(ROOT.parent.parent / "人工智能肺病项目" / "lmsignatures_repro")))
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(REPRO))

import data as D  # noqa: E402
from infer import load_net, predict_patient, reason_text, triage  # noqa: E402

CK = str(REPRO / "ckpt_v2")
OUT = str(REPRO / "out")
DEST = str(ROOT / "data" / "cases")

pats = D.load_patients().sort_values("pid").reset_index(drop=True)
folds = np.load(OUT + "/v1_feats.npz")["folds"]
y = pats["label"].to_numpy()

net0 = load_net(os.path.join(CK, "fold0_seed42.pt"))  # 与服务端 lung.onnx 同一份权重
cand = [j for j in range(len(pats)) if int(folds[j]) == 0]

rows = []
for j in cand:
    pid = int(pats.loc[j, "pid"])
    a0 = D.load_patch(D.ROI_DIR / f"{pid}_T0.npy")
    a1 = D.load_patch(D.ROI_DIR / f"{pid}_T1.npy")
    r = predict_patient(a0, a1, net0)
    months, tier = triage(r["p_cal"], r["lo"], r["hi"])
    rows.append(dict(pid=pid, label=int(y[j]), p=r["p_cal"], lo=r["lo"], hi=r["hi"],
                     tier=tier, months=months, fold=0))
    if len(rows) % 25 == 0:
        print(f"  {len(rows)}/{len(cand)}", flush=True)

rows.sort(key=lambda d: d["p"], reverse=True)

def pick(want, pred, taken):
    for d in rows:
        if d["pid"] in taken or not pred(d):
            continue
        return d
    return None

picked = {}

# 挑病例的硬约束：区间不能退化（hi-lo 太小说明 18 个视图看法完全一致，
# 现场讲"不确定性"就没东西可讲），p 也不能饱和到 0.999（看着像 bug 不像模型）。
def solid(d, lo_p, hi_p):
    return lo_p <= d["p"] <= hi_p and (d["hi"] - d["lo"]) > 0.03 and d["p"] < 0.995

cfg = [
    # 高危但没饱和：区间要张开，能讲"我们不是拍脑袋给个 0.97"
    ("case1_high_malignant",  lambda d: d["tier"] == "high" and d["label"] == 1 and solid(d, 0.80, 0.95)),
    # 转人工：区间跨过 0.65
    ("case2_recheck_uncertain", lambda d: d["tier"] == "recheck_by_radiologist" and d["label"] == 1 and solid(d, 0.60, 0.90)),
    # 中间地带：6 个月复查
    ("case3_mid_malignant",   lambda d: d["tier"] == "mid" and d["label"] == 1 and solid(d, 0.30, 0.60)),
    # 低位：12 个月，离阈值留足余量
    ("case4_low_benign",      lambda d: d["tier"] == "low" and d["label"] == 0 and d["p"] < 0.03),
    # 温和的假阳性：良性被判中危，建议 6 个月，错得"安全"，正好讲清楚代价
    ("case5_mid_falsepos",    lambda d: d["tier"] == "mid" and d["label"] == 0 and solid(d, 0.20, 0.55)),
]
taken = set()
for name, pred in cfg:
    d = pick(name, pred, taken)
    if d is None:
        print(f"!! 没找到 {name}")
        continue
    taken.add(d["pid"])
    picked[name] = d

os.makedirs(DEST, exist_ok=True)
manifest = []
for name, d in picked.items():
    pid = d["pid"]
    a0 = D.load_patch(D.ROI_DIR / f"{pid}_T0.npy")
    a1 = D.load_patch(D.ROI_DIR / f"{pid}_T1.npy")
    np.savez_compressed(os.path.join(DEST, f"{name}.npz"), roi=np.stack([a0, a1]).astype(np.float32))
    manifest.append(dict(
        case=name, pid=pid, label=d["label"], fold=d["fold"],
        p_cal=d["p"], lo=d["lo"], hi=d["hi"], tier=d["tier"], months=d["months"],
        reason=reason_text(d["tier"], d["p"], d["lo"], d["hi"]),
    ))
    print(f"{name:<24} pid={pid} label={d['label']} p={d['p']:.3f} "
          f"[{d['lo']:.2f},{d['hi']:.2f}] {d['tier']}")

with open(os.path.join(DEST, "manifest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
print("\n写入", DEST)
