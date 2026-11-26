"""内存/显存预算。

本机总内存 15.2 GB、可用经常只有 3~4 GB（被浏览器/剪辑软件占着），
所以预算必须按**可用**内存算，且要有上限，不能"有多少用多少"。
"""

from __future__ import annotations

from dataclasses import dataclass

import psutil

from ..config import AppConfig

# 抽帧缓冲区硬上限：单帧 1080p RGB ≈ 6 MB，1.5 GB ≈ 250 帧，够一个 30 帧块 + 前后参考帧。
FRAME_BUFFER_CEILING_MB = 1536
FRAME_BUFFER_FLOOR_MB = 256


@dataclass
class MemBudget:
    total_mb: int
    available_mb: int
    frame_buffer_mb: int
    source: str  # "auto" | "config"

    @property
    def safe(self) -> bool:
        return self.available_mb >= FRAME_BUFFER_FLOOR_MB

    def describe(self) -> str:
        return (
            f"总 {self.total_mb / 1024:.1f} GB / 可用 {self.available_mb / 1024:.1f} GB / "
            f"预算 {self.frame_buffer_mb} MB（{self.source}）"
        )


def resolve_mem_budget(cfg: AppConfig | None = None) -> MemBudget:
    vm = psutil.virtual_memory()
    total_mb = int(vm.total / (1024**2))
    avail_mb = int(vm.available / (1024**2))
    configured = cfg.runtime.frame_buffer_mb if cfg is not None else 0
    if configured and configured > 0:
        return MemBudget(total_mb, avail_mb, configured, "config")
    auto = int(min(avail_mb * 0.5, FRAME_BUFFER_CEILING_MB))
    auto = max(FRAME_BUFFER_FLOOR_MB, auto)
    return MemBudget(total_mb, avail_mb, auto, "auto")


def frames_fit(budget_mb: int, width: int, height: int, *, bytes_per_px: int = 3) -> int:
    """给定预算能同时驻留多少帧（向下取整，至少 1）。"""
    per_frame = max(1, width * height * bytes_per_px)
    return max(1, int(budget_mb * 1024 * 1024 // per_frame))
