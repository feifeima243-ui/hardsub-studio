"""文本像素掩膜：把"像文字"的像素挑出来。

用途有三处，所以单独成模块：
- M1 标定：统计各候选带里文字像素占比 / 相邻帧变化率；
- M3：同一套掩膜做 E(t)，定位字幕进出场边界；
- M5：作为笔画级擦除掩膜的初值（再膨胀覆盖描边/投影）。

假设（要有意识地维护）：
- 硬字幕以浅色（白/黄）为主，与背景有足够亮度差；
- 字形笔画是细长结构，边缘梯度强；
- 这是**启发式**，不是检测模型。M2 的真实 OCR 框会覆盖它、纠正它。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float32)


@dataclass(frozen=True)
class Band:
    """按画面高度比例定义的横向条带。"""

    name: str
    y0: float
    y1: float
    x0: float = 0.0
    x1: float = 1.0

    def crop(self, rgb: np.ndarray) -> np.ndarray:
        h, w = rgb.shape[:2]
        r0, r1 = int(self.y0 * h), int(self.y1 * h)
        c0, c1 = int(self.x0 * w), int(self.x1 * w)
        r1, c1 = max(r1, r0 + 1), max(c1, c0 + 1)
        return rgb[r0:r1, c0:c1]


def to_luma(rgb: np.ndarray) -> np.ndarray:
    return rgb.astype(np.float32) @ LUMA_WEIGHTS


def text_mask(
    rgb: np.ndarray,
    *,
    bright_pct: float = 97.0,
    bright_floor: float = 170.0,
    edge_threshold: float = 24.0,
    dilate: int = 1,
) -> np.ndarray:
    """返回 bool 掩膜：亮 + 有强梯度的像素（文字笔画）。

    只取"亮"会误伤白色背景，只取"边缘"会误伤纹理，取交集后噪声小很多。
    dilate 用于把笔画内部（无梯度区域）补回来。
    """
    luma = to_luma(rgb)
    hi = max(bright_floor, float(np.percentile(luma, bright_pct)))
    bright = luma >= hi

    gx = np.zeros_like(luma)
    gy = np.zeros_like(luma)
    gx[:, 1:] = np.abs(np.diff(luma, axis=1))
    gy[1:, :] = np.abs(np.diff(luma, axis=0))
    edge = (gx + gy) >= edge_threshold

    mask = bright & edge
    for _ in range(max(0, dilate)):
        m = mask.copy()
        m[1:, :] |= mask[:-1, :]
        m[:-1, :] |= mask[1:, :]
        m[:, 1:] |= mask[:, :-1]
        m[:, :-1] |= mask[:, 1:]
        mask = m
    return mask


def coverage(mask: np.ndarray) -> float:
    return float(mask.mean()) if mask.size else 0.0


def mask_signature(mask: np.ndarray, grid: tuple[int, int] = (8, 64)) -> np.ndarray:
    """把掩膜压成固定大小的小数图，用于跨帧比较（对抖动不敏感）。"""
    h, w = mask.shape
    gh, gw = grid
    out = np.zeros((gh, gw), dtype=np.float32)
    if h < gh or w < gw:
        return mask.astype(np.float32)
    ys = np.linspace(0, h, gh + 1).astype(int)
    xs = np.linspace(0, w, gw + 1).astype(int)
    for i in range(gh):
        for j in range(gw):
            cell = mask[ys[i] : ys[i + 1], xs[j] : xs[j + 1]]
            out[i, j] = cell.mean() if cell.size else 0.0
    return out


def signature_change(a: np.ndarray, b: np.ndarray) -> float:
    """0~1：两张签名图的相对差异（连续值，不做二值化）。

    早期版本用 >0.5 二值化后算 XOR，但文字笔画很稀疏、单格占比通常 <10%，
    二值化后几乎全是 0，导致"轻微变化"被算成 1.0。改成 L1/总量归一化。
    """
    if a.shape != b.shape:
        return 1.0
    total = float(a.sum() + b.sum())
    if total <= 1e-6:
        return 0.0
    return float(min(1.0, float(np.abs(a - b).sum()) / total))
