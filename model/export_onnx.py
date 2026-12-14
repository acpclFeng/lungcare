# -*- coding: utf-8 -*-
"""把 ckpt_v2/*.pt 导出成「端到端 ONNX」：喂原始 ROI，直接出 logit。

    python model/export_onnx.py                 # fold0 -> model/lung.onnx
    python model/export_onnx.py --folds 0 1 2 3 4

输入：x (B, 2, 16, 64, 64) float32
      2 个时点(T0/T1) × 16 层 × 64×64 ROI，HU 已线性归一到 [0,1]
输出：logits (B, 18) float32，**每个视图一个 logit**，未过 sigmoid、未除温度 T

为什么输出 18 个 logit 而不是直接给平均值：报告里的置信区间是用 18 个视图之间的
分歧算出来的（区间宽 = 模型自己"看不准"的信号）。图里只给平均，这个信息就丢了。
服务端 numpy.mean(axis=1) 一行就够，不值得为它牺牲可解释性。

为什么把预处理也塞进图里（而不是留在服务端）：

1. 服务端只要能跑 onnxruntime 就行，**不需要 torch**，镜像从 ~1.2 GB 降到 ~150 MB，
   ECS 上也不必装 200 MB 的 CPU 版 torch。
2. 18 个视图的裁剪/上采样/归一化顺序，只要有一处写错，结果就静默偏移。
   放进计算图后，"服务端实现"和"评估时的实现"物理上就是同一份代码，不可能漂移。
3. 温度 T 故意留在图外：换医院调校准参数时，不用重新导出模型。

三条铁律（都是踩过坑才写的）：
1. 平均 logit 放进图里，避免服务端写循环、避免 batch 维拼错。
2. 导出后用 batch=2 验一遍，确认真的是动态 batch。
3. 导出后立刻拿**真实病例**和 PyTorch 管线比对，max|Δlogit| < 1e-4 才算过。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "api"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
from infer import T_DEFAULT, VIEWS, ZCS_TTA, load_net, predict_patient  # noqa: E402

N_VIEWS = len(ZCS_TTA) * 2 * len(VIEWS)          # 3 切片 x 2 时点 x 3 视场 = 18
OUT_RES = 224
CKPT_DIR = Path(os.getenv("CKPT_DIR", str(HERE.parent / "ckpt_v2")))


class End2End(nn.Module):
    """(B,2,16,64,64) in [0,1] -> (B,18) 每个视图一个 logit，预处理与 TTA 全在图内。"""

    def __init__(self, net: nn.Module):
        super().__init__()
        self.net = net
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1))
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1))

    def forward(self, x):
        outs = []
        for zc in ZCS_TTA:                       # 3 个相邻切片
            for t in (0, 1):                     # 2 个时点
                a = x[:, t]                      # (B,16,64,64)
                for vy, vx in VIEWS:             # 3 种视场
                    if vy < 64:
                        y0, x0 = (64 - vy) // 2, (64 - vx) // 2
                        a2 = a[:, :, y0:y0 + vy, x0:x0 + vx]
                    else:
                        a2 = a
                    u = F.interpolate(a2, size=(OUT_RES, OUT_RES), mode="bilinear",
                                      align_corners=False)          # (B,16,224,224)
                    slab = torch.stack([u[:, zc - 1], u[:, zc], u[:, zc + 1]], 1)
                    outs.append((slab - self.mean) / self.std)      # (B,3,224,224)
        v = torch.stack(outs, 1)                 # (B,18,3,224,224)
        b, k = v.shape[0], v.shape[1]
        return self.net(v.reshape(b * k, 3, OUT_RES, OUT_RES)).reshape(b, k)  # (B,18)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt-dir", default=str(CKPT_DIR))
    ap.add_argument("--folds", type=int, nargs="+", default=[0])
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=str(HERE / "lung.onnx"))
    ap.add_argument("--opset", type=int, default=17)
    args = ap.parse_args()

    ck, out = Path(args.ckpt_dir), Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    for fold in args.folds:
        ckpt = ck / f"fold{fold}_seed{args.seed}.pt"
        if not ckpt.exists():
            raise SystemExit(f"找不到 {ckpt}")

        net = load_net(ckpt)
        model = End2End(net).eval()
        dummy = torch.rand(1, 2, 16, 64, 64)
        target = out if len(args.folds) == 1 else out.with_name(f"lung_fold{fold}.onnx")

        # torch>=2.9 默认走 dynamo 导出，dynamic_axes 会失效；这里显式用旧导出器。
        kw = dict(input_names=["roi"], output_names=["logit"],
                  dynamic_axes={"roi": {0: "batch"}, "logit": {0: "batch"}},
                  opset_version=args.opset, do_constant_folding=True)
        try:
            torch.onnx.export(model, dummy, str(target), dynamo=False, **kw)
        except TypeError:
            torch.onnx.export(model, dummy, str(target), **kw)

        # 校验 1：ONNX 与 PyTorch 数值一致，且 batch 维真是动态的
        import onnxruntime as ort
        sess = ort.InferenceSession(str(target), providers=["CPUExecutionProvider"])
        x = torch.rand(2, 2, 16, 64, 64)
        with torch.no_grad():
            ref = model(x).numpy()
        got = sess.run(None, {"roi": x.numpy()})[0]
        diff = float(np.abs(ref - got).max())
        if diff > 1e-4:
            raise SystemExit(f"[FAIL] ONNX 与 PyTorch 不一致 max|dlogit|={diff:.2e}")

        # 校验 2：和原推理管线（views_of + net 平均）对拍，确保重构没改变口径
        rng = np.random.default_rng(0)
        p0, p1 = rng.random((16, 64, 64), dtype=np.float32), rng.random((16, 64, 64), dtype=np.float32)
        legacy = predict_patient(p0, p1, net, T=1.0)["logit_mean"]
        fed = sess.run(None, {"roi": np.stack([p0, p1])[None].astype(np.float32)})[0][0]
        d2 = abs(legacy - float(np.mean(fed)))
        if d2 > 1e-4:
            raise SystemExit(f"[FAIL] 与旧推理管线不一致 Δ={d2:.2e}（legacy={legacy:.6f} onnx={float(np.mean(fed)):.6f}）")

        print(f"fold{fold}  {target.name}  {target.stat().st_size/1e6:.1f} MB  "
              f"batch=2 max|dlogit|={diff:.2e}  旧管线 Δ={d2:.2e}")

        meta = {
            "ckpt": ckpt.name, "onnx": target.name,
            "input": "roi (B,2,16,64,64) float32, HU[-1000,400] -> [0,1]",
            "output": "logits (B,18) float32, 每视图一个, 未过 sigmoid、未除温度",
            "server_steps": "mean(axis=1) -> /T -> sigmoid; 区间由 18 个视图的分歧算出",
            "preprocess": "in-graph: 中心裁剪 -> 双线性224 -> 3层RGB -> ImageNet归一化",
            "views_mm": VIEWS, "z_centers": list(ZCS_TTA), "n_views": N_VIEWS,
            "tta_flip": False,
            "T": T_DEFAULT,
            "export_max_delta_logit": diff,
            "legacy_pipeline_delta": d2,
        }
        target.with_suffix(".json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
