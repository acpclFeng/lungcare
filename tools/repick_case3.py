# -*- coding: utf-8 -*-
"""只为 case3 换一个「图像质量可用」的病例。

原 case3 的 ROI 均值 0.655（其余病例在 0.10~0.34），整块偏亮，64×64 缩略图上
几乎是一片灰，演示时像坏图。这里在 fold0 留出集里重挑一个同类（mid + 恶性 +
区间张开）且 ROI 对比度正常的样本，只替换 case3 一个文件，其余病例不动。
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
NAME = "case3_mid_malignant"

pats = D.load_patients().sort_values("pid").reset_index(drop=True)
folds = np.load(OUT + "/v1_feats.npz")["folds"]
y = pats["label"].to_numpy()

mf = json.loads(open(os.path.join(DEST, "manifest.json"), encoding="utf-8").read())
used = {it["pid"] for it in mf if it["case"] != NAME}
cur = next(it for it in mf if it["case"] == NAME)
print("当前 case3 pid =", cur["pid"])


def roi_stats(pid):
    a0 = D.load_patch(D.ROI_DIR / f"{pid}_T0.npy")
    a1 = D.load_patch(D.ROI_DIR / f"{pid}_T1.npy")
    return (float(min(a0.mean(), a1.mean())), float(min(a0.std(), a1.std())), a0, a1)


net0 = load_net(os.path.join(CK, "fold0_seed42.pt"))
cands = [j for j in range(len(pats)) if int(folds[j]) == 0]
print(f"fold0 候选 {len(cands)} 例")

best = None
for k, j in enumerate(cands):
    pid = int(pats.loc[j, "pid"])
    if pid in used or y[j] != 1:
        continue
    mean_, std_, a0, a1 = roi_stats(pid)
    if mean_ > 0.45 or std_ < 0.06:      # 太亮 / 太平 ， 缩略图上没东西可看
        continue
    r = predict_patient(a0, a1, net0)
    months, tier = triage(r["p_cal"], r["lo"], r["hi"])
    if tier != "mid" or not (0.30 <= r["p_cal"] <= 0.60):
        continue
    if (r["hi"] - r["lo"]) <= 0.03 or r["p_cal"] >= 0.995:
        continue
    print(f"  pid={pid} p={r['p_cal']:.3f} [{r['lo']:.2f},{r['hi']:.2f}] "
          f"mean={mean_:.3f} std={std_:.3f} lesionsize={pats.loc[j, 'lesionsize']}")
    best = dict(pid=pid, j=j, p=r["p_cal"], lo=r["lo"], hi=r["hi"],
                tier=tier, months=months, mean=mean_, std=std_, a0=a0, a1=a1)
    break

if best is None:
    raise SystemExit("没找到合适的替换病例")

np.savez_compressed(os.path.join(DEST, f"{NAME}.npz"), roi=np.stack([best["a0"], best["a1"]]).astype(np.float32))
for it in mf:
    if it["case"] == NAME:
        it.update(pid=best["pid"], label=1, fold=0,
                  p_cal=round(best["p"], 4), lo=round(best["lo"], 4), hi=round(best["hi"], 4),
                  tier=best["tier"], months=best["months"],
                  reason=reason_text(best["tier"], best["p"], best["lo"], best["hi"]))
        ls = pats.loc[best["j"], "lesionsize"]
        it["lesion_mm"] = None if (ls is None or float(ls) != float(ls)) else float(ls)
        it["interval_days"] = int(pats.loc[best["j"], "scr_days1"] - pats.loc[best["j"], "scr_days0"])
        it["days_t0"] = int(pats.loc[best["j"], "scr_days0"])
        it["days_t1"] = int(pats.loc[best["j"], "scr_days1"])
        it["age"] = int(pats.loc[best["j"], "age"])
        it["sex"] = "女" if int(pats.loc[best["j"], "gender"]) == 2 else "男"

open(fr"{DEST}\manifest.json", "w", encoding="utf-8").write(
    json.dumps(mf, ensure_ascii=False, indent=2))
print("\n已替换 case3 ->", json.dumps(next(it for it in mf if it["case"] == NAME),
                                     ensure_ascii=False))
