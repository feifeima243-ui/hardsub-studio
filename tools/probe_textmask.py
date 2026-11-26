"""调参小工具：看 textmask 在真实样本上的时间序列，判断信号是否可用。

不做任何"检测"，只打印每条带的覆盖率与相邻采样点的签名变化率。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.media.reader import sample_frames  # noqa: E402
from hardsub.vision.textmask import (  # noqa: E402
    Band,
    coverage,
    mask_signature,
    signature_change,
    text_mask,
)

VIDEO = Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\17928\Desktop\tiktok\Jewelry Video\1.mp4")
FPS = float(sys.argv[2]) if len(sys.argv) > 2 else 12.0

BANDS = [
    Band("mid", 0.22, 0.58),
    Band("bottom", 0.68, 0.85),
]


def spark(values: list[float], width: int = 60) -> str:
    chars = " .:-=+*#%@"
    if not values:
        return ""
    lo, hi = min(values), max(values)
    span = max(hi - lo, 1e-9)
    step = max(1, len(values) // width)
    out = []
    for i in range(0, len(values), step):
        v = values[i]
        k = int((v - lo) / span * (len(chars) - 1))
        out.append(chars[k])
    return "".join(out)


def main() -> None:
    import av

    with av.open(str(VIDEO)) as c:
        dur = float(c.duration) / 1e6 if c.duration else 30.0
    n = int(dur * FPS)
    times = [(i + 0.5) / FPS for i in range(n)]

    print(f"视频: {VIDEO.name}  时长={dur:.2f}s  采样={FPS:g}fps  点数={len(times)}")

    per_band: dict[str, dict[str, list[float]]] = {b.name: {"cov": [], "chg": []} for b in BANDS}
    prev_sig: dict[str, np.ndarray | None] = {b.name: None for b in BANDS}
    ts: list[float] = []

    for fr in sample_frames(str(VIDEO), times):
        ts.append(fr.t)
        for b in BANDS:
            m = text_mask(b.crop(fr.rgb))
            sig = mask_signature(m)
            cov = coverage(m)
            chg = signature_change(prev_sig[b.name], sig) if prev_sig[b.name] is not None else 0.0
            per_band[b.name]["cov"].append(cov)
            per_band[b.name]["chg"].append(chg)
            prev_sig[b.name] = sig

    for name, series in per_band.items():
        cov = np.array(series["cov"])
        chg = np.array(series["chg"])
        print()
        print(f"[{name}] 覆盖率 min={cov.min():.4f} p50={np.median(cov):.4f} max={cov.max():.4f}")
        print(f"  cov 曲线: {spark(list(cov))}")
        print(f"  变化率   min={chg.min():.3f} p50={np.median(chg):.3f} max={chg.max():.3f}")
        print(f"  chg 曲线: {spark(list(chg), 90)}")
        # 打印变化率最高的前 8 个时刻
        top = np.argsort(chg)[-8:][::-1]
        print("  变化最大的时刻: " + ", ".join(f"{ts[i]:.2f}s({chg[i]:.2f})" for i in top))
    print()
    print("提示：cov 阶跃 = 字幕出现/消失；chg 尖峰 = 换行。看两者是否对得上人眼观察。")


if __name__ == "__main__":
    main()
