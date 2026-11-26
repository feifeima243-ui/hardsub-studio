"""硬件探测：给 doctor 与 ResourceBroker 提供事实，不做任何"猜测式优化"。"""

from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil


@dataclass
class GpuInfo:
    index: int
    name: str
    total_mb: int
    free_mb: int | None = None
    driver: str | None = None
    compute_cap: str | None = None

    @property
    def is_blackwell(self) -> bool:
        """RTX 50 系 (sm_120)。需要 torch cu128 轮子，否则 kernel 缺失。"""
        return "RTX 50" in self.name.upper()


@dataclass
class TorchInfo:
    installed: bool = False
    version: str | None = None
    cuda_available: bool = False
    cuda_version: str | None = None
    device_names: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def usable(self) -> bool:
        return self.installed and self.cuda_available


@dataclass
class HardwareInfo:
    os_name: str
    os_version: str
    arch: str
    python_version: str
    python_exe: str
    in_venv: bool
    venv_path: str | None
    cpu_name: str
    cpu_physical: int
    cpu_logical: int
    ram_total_gb: float
    ram_available_gb: float
    gpus: list[GpuInfo] = field(default_factory=list)
    torch: TorchInfo = field(default_factory=TorchInfo)
    disk_free_gb: float = 0.0
    disk_path: str = "."

    @property
    def has_nvidia(self) -> bool:
        return bool(self.gpus)

    @property
    def primary_vram_mb(self) -> int:
        return max((g.total_mb for g in self.gpus), default=0)

    def effective_device(self, requested: str = "auto") -> str:
        if requested in ("cuda", "cpu"):
            return requested
        return "cuda" if self.torch.usable else "cpu"

    def as_dict(self) -> dict[str, Any]:
        return {
            "os": f"{self.os_name} {self.os_version}",
            "arch": self.arch,
            "python": self.python_version,
            "python_exe": self.python_exe,
            "in_venv": self.in_venv,
            "venv_path": self.venv_path,
            "cpu": self.cpu_name,
            "cpu_physical": self.cpu_physical,
            "cpu_logical": self.cpu_logical,
            "ram_total_gb": round(self.ram_total_gb, 2),
            "ram_available_gb": round(self.ram_available_gb, 2),
            "gpus": [
                {
                    "index": g.index,
                    "name": g.name,
                    "total_mb": g.total_mb,
                    "free_mb": g.free_mb,
                    "driver": g.driver,
                    "compute_cap": g.compute_cap,
                }
                for g in self.gpus
            ],
            "torch": {
                "installed": self.torch.installed,
                "version": self.torch.version,
                "cuda_available": self.torch.cuda_available,
                "cuda_version": self.torch.cuda_version,
                "device_names": self.torch.device_names,
                "error": self.torch.error,
            },
            "disk_free_gb": round(self.disk_free_gb, 1),
        }


def _run(cmd: list[str], timeout: int = 8) -> str | None:
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace"
        )
        if out.returncode != 0:
            return None
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _query_nvidia() -> list[GpuInfo]:
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    if not Path(exe).exists():
        return []
    raw = _run(
        [
            exe,
            "--query-gpu=index,name,memory.total,memory.free,driver_version,compute_cap",
            "--format=csv,noheader,nounits",
        ]
    )
    if not raw:
        # 老驱动没有 compute_cap 字段，降级再查一次
        raw = _run(
            [exe, "--query-gpu=index,name,memory.total,memory.free,driver_version", "--format=csv,noheader,nounits"]
        )
    if not raw:
        return []
    gpus: list[GpuInfo] = []
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            continue
        try:
            gpus.append(
                GpuInfo(
                    index=int(parts[0]),
                    name=parts[1],
                    total_mb=int(float(parts[2])),
                    free_mb=int(float(parts[3])),
                    driver=parts[4],
                    compute_cap=parts[5] if len(parts) > 5 else None,
                )
            )
        except ValueError:
            continue
    return gpus


def _query_torch() -> TorchInfo:
    try:
        import torch  # noqa: PLC0415
    except Exception as exc:  # pragma: no cover - 取决于环境
        return TorchInfo(installed=False, error=f"{type(exc).__name__}: {exc}")
    info = TorchInfo(installed=True, version=getattr(torch, "__version__", None))
    try:
        info.cuda_available = bool(torch.cuda.is_available())
        info.cuda_version = getattr(torch.version, "cuda", None)
        if info.cuda_available:
            info.device_names = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
    except Exception as exc:  # pragma: no cover
        info.error = f"{type(exc).__name__}: {exc}"
    return info


def _os_version() -> str:
    """Windows: '11 (build 26200)'；其他: platform.release()。"""
    if platform.system() == "Windows":
        try:
            ver = sys.getwindowsversion()  # type: ignore[attr-defined]
            name = "11" if ver.build >= 22000 else ("10" if ver.build >= 10240 else str(ver.major))
            return f"{name} (build {ver.build})"
        except Exception:
            pass
    return platform.release()


def _cpu_name() -> str:
    if platform.system() == "Windows":
        try:
            import winreg  # noqa: PLC0415

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            ) as key:
                name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                return str(name).strip()
        except Exception:
            pass
    return platform.processor() or "unknown"


def probe_hardware(disk_path: str | Path = ".") -> HardwareInfo:
    vm = psutil.virtual_memory()
    # runs/ 可能还不存在：向上找到第一个存在的祖先再测磁盘
    path = Path(disk_path).resolve()
    probe_dir = path
    while not probe_dir.exists() and probe_dir != probe_dir.parent:
        probe_dir = probe_dir.parent
    try:
        free_gb = psutil.disk_usage(str(probe_dir)).free / (1024**3)
    except OSError:
        free_gb = 0.0

    return HardwareInfo(
        os_name=platform.system(),
        os_version=_os_version(),
        arch=platform.machine(),
        python_version=platform.python_version(),
        python_exe=sys.executable,
        in_venv=sys.prefix != getattr(sys, "base_prefix", sys.prefix),
        venv_path=sys.prefix if sys.prefix != getattr(sys, "base_prefix", sys.prefix) else None,
        cpu_name=_cpu_name(),
        cpu_physical=psutil.cpu_count(logical=False) or 0,
        cpu_logical=psutil.cpu_count(logical=True) or 0,
        ram_total_gb=vm.total / (1024**3),
        ram_available_gb=vm.available / (1024**3),
        gpus=_query_nvidia(),
        torch=_query_torch(),
        disk_free_gb=free_gb,
        disk_path=str(path),
    )


@dataclass
class PerfEstimate:
    """粗排预估。只用于"告诉用户要等多久"，不作为任何自动化决策依据。

    M0 用固定系数，M7 用 tools/bench.py 的实测值替换。
    """

    device: str
    total_minutes: float
    breakdown: dict[str, float]
    caveats: list[str] = field(default_factory=list)


# 经验系数：1080p / 30fps / 每视频分钟
_FACTOR_GPU = {"ocr": 0.55, "asr": 0.12, "inpaint": 2.2, "burn": 0.45, "misc": 0.25}
_FACTOR_CPU = {"ocr": 2.4, "asr": 1.1, "inpaint": 9.0, "burn": 1.6, "misc": 0.6}


def estimate_runtime(
    hw: HardwareInfo, *, duration_s: float, width: int, height: int, fps: float
) -> PerfEstimate:
    minutes = max(duration_s, 1.0) / 60.0
    # 分辨率相对 1080p 的像素比（线性折半处理，避免 4K 被高估太多）
    pixels = max(width * height, 1)
    res_scale = (pixels / (1920 * 1080)) ** 0.75
    fps_scale = max(fps, 1.0) / 30.0

    device = "cuda" if hw.torch.usable else "cpu"
    factors = _FACTOR_GPU if device == "cuda" else _FACTOR_CPU
    breakdown = {
        k: v * minutes * res_scale * fps_scale for k, v in factors.items()
    }
    total = sum(breakdown.values())

    caveats: list[str] = []
    if device == "cpu":
        caveats.append("未检测到可用的 CUDA 环境，走 CPU 路径，耗时约为 GPU 的 5~10 倍")
    if hw.torch.installed and hw.torch.cuda_available is False and hw.has_nvidia:
        caveats.append("有 NVIDIA GPU 但 torch 不可用 CUDA（RTX 50 系需 cu128 轮子）")
    if hw.primary_vram_mb and hw.primary_vram_mb < 6000:
        caveats.append(f"显存仅 {hw.primary_vram_mb} MB，ProPainter 与常驻多模型不可用")
    if hw.ram_total_gb < 16:
        caveats.append(f"内存 {hw.ram_total_gb:.1f} GB，并发必须为 1，长视频风险高")
    return PerfEstimate(device=device, total_minutes=total, breakdown=breakdown, caveats=caveats)


def estimate_to_json(est: PerfEstimate) -> str:
    return json.dumps(
        {
            "device": est.device,
            "total_minutes": round(est.total_minutes, 1),
            "breakdown": {k: round(v, 2) for k, v in est.breakdown.items()},
            "caveats": est.caveats,
        },
        ensure_ascii=False,
    )
