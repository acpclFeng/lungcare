# -*- coding: utf-8 -*-
"""肺影随访 · 模型推理层

这一层是团队自己的科研资产（V2 微调的 ResNet18 + 多切片 TTA + 温度校准），
不属于 CodeArts 生成的部分——材料里写的也是「CodeArts 擅长生成结构，不该替人做决策」。

被 api/main.py 调用，三件事：
    1. load_net()           加载 ckpt_v2/*.pt
    2. predict_patient()    两张 ROI (16,64,64) -> 校准概率 + 区间
    3. triage()             校准概率 -> 随访间隔 / 转人工

口径与 lmsignatures_repro 一致：
    18 个视图 = 3 个相邻切片 (zc=6,8,10) × 2 个时点 × 3 种视场 (64/48/32 mm)
    p = sigmoid(mean(logit) / T)，T≈1.5（跨折拟合）
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torchvision.models import resnet18

VIEWS = [(64, 64), (48, 48), (32, 32)]   # 三种视场（mm），模拟不同结节大小
OUT_RES = 224
ZC = 8                                   # 单次推理的中心层
ZCS_TTA = (6, 8, 10)                     # 部署 TTA：3 个相邻切片各算一遍
TTA_FLIP = False                         # 不加左右翻转（消融显示翻转略降，见 v2_tta.json）
T_DEFAULT = 1.5                          # 温度缩放参数（跨折拟合，均值≈1.50）

# 决策层（阈值 / 分档 / 报告话术）放在 decide.py——那个文件零依赖，服务端直接用。
# 这里 re-export，是为了离线脚本和评估代码还能 `from infer import triage`。
try:                                     # 包内导入（uvicorn 从仓库根启动时走这条）
    from .decide import THR, triage, reason_text, triage_cn  # noqa: F401
except ImportError:                      # 脚本直跑（export_onnx.py 把 api/ 加进 sys.path）
    from decide import THR, triage, reason_text, triage_cn  # noqa: F401

_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(3, 1, 1)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(3, 1, 1)


def view_slab(a: np.ndarray, vy: int, vx: int, zc: int = ZC) -> torch.Tensor:
    """(16,64,64) float in [0,1] -> (3,224,224) ImageNet 归一化。

    与 v1_features.view_slab 逐行等价：中心裁剪 -> 双线性上采样到 224
    -> 取连续 3 层当 RGB -> 减均值除标准差。
    """
    if vy < 64:
        y0, x0 = (64 - vy) // 2, (64 - vx) // 2
        a = a[:, y0:y0 + vy, x0:x0 + vx]
    t = torch.from_numpy(np.ascontiguousarray(a, dtype=np.float32))[None]
    t = F.interpolate(t, size=(OUT_RES, OUT_RES), mode="bilinear",
                      align_corners=False)[0]
    slab = t[[zc - 1, zc, zc + 1]]                      # (3,224,224)
    return (slab - torch.from_numpy(_MEAN)) / torch.from_numpy(_STD)


def views_of(a_t0: np.ndarray, a_t1: np.ndarray,
             tta: bool = True, flip: bool | None = None) -> torch.Tensor:
    """两张 ROI -> (K,3,224,224)。tta=True 时 K=18（3 切片 × 2 时点 × 3 视场）。"""
    zcs = ZCS_TTA if tta else (ZC,)
    flip = TTA_FLIP if flip is None else flip
    out = []
    for zc in zcs:
        for a in (a_t0, a_t1):
            for vy, vx in VIEWS:
                t = view_slab(a, vy, vx, zc)
                if flip:
                    t = torch.flip(t, dims=[2])         # 左右翻转
                out.append(t)
    return torch.stack(out)


def load_net(ckpt: str | Path, device: str = "cpu") -> nn.Module:
    """加载一折权重。兼容三种存法：纯 state_dict / {"net": sd} / DataParallel 前缀。"""
    net = resnet18(weights=None)                        # 权重全在 ckpt 里，不联网
    net.fc = nn.Linear(net.fc.in_features, 1)
    sd = torch.load(str(ckpt), map_location="cpu", weights_only=False)
    if isinstance(sd, dict):
        for key in ("net", "model", "state_dict"):
            if key in sd and isinstance(sd[key], dict):
                sd = sd[key]
                break
    sd = {k.replace("module.", "", 1): v for k, v in sd.items()}
    missing, _ = net.load_state_dict(sd, strict=False)
    if missing:
        raise RuntimeError(f"权重不匹配，缺少: {missing[:5]}")
    return net.eval().to(device)


@torch.no_grad()
def predict_patient(a_t0: np.ndarray, a_t1: np.ndarray, net: nn.Module,
                    device: str = "cpu", T: float = T_DEFAULT,
                    tta: bool = True) -> dict:
    """两张 (16,64,64) ROI -> K 个视图 -> 温度校准后的概率与视图间区间。

    注意聚合顺序：训练时是 `net(x).view(n,-1).mean(1)`，**先平均 logit 再激活**。
    所以这里也必须 p = sigmoid(mean(logit)/T)；若改成「每视图先 sigmoid 再平均」，
    非线性变换后的均值会和训练目标不一致，概率整体偏移（实测 0.83 vs 0.92）。
    """
    x = views_of(a_t0, a_t1, tta=tta).to(device)
    logits = net(x).view(-1).cpu()                      # (K,)

    logit_mean = float(logits.mean())
    p_cal = 1.0 / (1.0 + math.exp(-logit_mean / T))
    p_view = torch.sigmoid(logits / T).numpy()

    # 视图间离散度：多切片/多视场之间看法不一致时，区间自然变宽。
    # 这是「模型自身的不确定性」，不是统计抽样误差，不要写成 95% CI。
    sd = float(p_view.std(ddof=1)) if len(p_view) > 1 else 0.0
    half = 1.96 * sd / math.sqrt(len(p_view))
    return {
        "p_cal": round(p_cal, 4),
        "lo": round(max(0.0, p_cal - half), 4),
        "hi": round(min(1.0, p_cal + half), 4),
        "p_views": [round(float(v), 4) for v in p_view],
        "n_views": int(len(p_view)),
        "logit_mean": round(logit_mean, 4),
        "T": T,
    }

