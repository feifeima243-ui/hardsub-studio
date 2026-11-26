"""GPU 显存探针：用 nvidia-smi 检查"卸载后是否真的还了显存"。

为什么需要它：Ollama 的 `keep_alive: 0` 是**请求**，不是同步保证。
M5 起擦除前如果不确认显存真的空出来，LaMa 会直接 OOM——而 OOM 的报错信息
通常只有一句 "CUDA out of memory"，很难看出是上游没卸载干净。
"""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass


@dataclass
class GpuMemory:
    index: int
    used_mb: int
    free_mb: int
    total_mb: int

    @property
    def used_ratio(self) -> float:
        return self.used_mb / self.total_mb if self.total_mb else 0.0


def _smi_path() -> str | None:
    return shutil.which("nvidia-smi") or (r"C:\Windows\System32\nvidia-smi.exe" if shutil.os.name == "nt" else None)


def read_gpu_memory(index: int = 0, *, timeout: int = 8) -> GpuMemory | None:
    """读单卡显存；没有 nvidia-smi / 解析失败返回 None（不抛）。"""
    exe = _smi_path()
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=index,memory.used,memory.free,memory.total", "--format=csv,noheader,nounits", "-i", str(index)],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    parts = [p.strip() for p in out.stdout.strip().splitlines()[0].split(",")]
    try:
        return GpuMemory(index=int(parts[0]), used_mb=int(float(parts[1])), free_mb=int(float(parts[2])), total_mb=int(float(parts[3])))
    except (ValueError, IndexError):
        return None


def wait_vram_free(
    need_mb: int,
    *,
    index: int = 0,
    timeout_s: float = 20.0,
    poll_s: float = 1.0,
    log=None,
) -> tuple[bool, GpuMemory | None]:
    """等到显存空闲 ≥ need_mb；超时返回 (False, 最后一次读数)。"""
    deadline = time.monotonic() + max(0.0, timeout_s)
    last = None
    while True:
        last = read_gpu_memory(index)
        if last is not None and last.free_mb >= need_mb:
            return True, last
        if time.monotonic() >= deadline:
            return False, last
        if log:
            log(f"等待显存释放：需要 {need_mb}MB，当前空闲 {last.free_mb if last else '?'}MB")
        time.sleep(poll_s)


def describe(mem: GpuMemory | None) -> str:
    if mem is None:
        return "无法读取显存（无 nvidia-smi）"
    return f"GPU{mem.index}: 已用 {mem.used_mb}MB / 空闲 {mem.free_mb}MB / 共 {mem.total_mb}MB"
