"""统一下载入口：所有 >100MB 的东西都必须落到 `paths.download_dir`（D 盘）。

为什么单独一个模块：
- 评审定了硬约束——不许往 C 盘下大文件（HF 缓存、模型权重、安装包、pip 缓存都算）；
- 各脚本（bootstrap_env / bootstrap_ollama / fetch_*）如果各自拼路径，迟早有一条漏掉；
- 把 `HF_HOME` / `HF_ENDPOINT` / 目标目录集中在这里设置，进程内所有库都跟着走。

用法：
    from hardsub.runtime.paths import prepare_env, download_path
    prepare_env(cfg.paths)          # 必须在 import huggingface_hub 之前调用
    dest = download_path("models", "lama.onnx")
"""

from __future__ import annotations

import os
from pathlib import Path

from ..config import PathsCfg


def prepare_env(paths: PathsCfg, *, hf_mirror: bool = True) -> dict[str, str]:
    """设置并导出环境变量；返回实际生效的键值，便于日志与测试。"""
    dl = Path(paths.download_dir)
    models = Path(paths.models_dir)
    hf = Path(paths.hf_home)
    for d in (dl, models, hf):
        d.mkdir(parents=True, exist_ok=True)

    env = {
        "HSR_DOWNLOAD_DIR": str(dl),
        "HF_HOME": str(hf),
        "HF_HUB_CACHE": str(hf / "hub"),
        "OLLAMA_MODELS": paths.ollama_models_dir,
        # 关掉 HF 符号链接（Windows 非管理员无权限，会产生大量告警）
        "HF_HUB_DISABLE_SYMLINKS_WARNING": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
    }
    if hf_mirror:
        env["HF_ENDPOINT"] = "https://hf-mirror.com"
    for k, v in env.items():
        os.environ.setdefault(k, v)
        if k.startswith("HF_") or k.startswith("OLLAMA") or k == "HSR_DOWNLOAD_DIR":
            os.environ[k] = v  # 这几个必须强制覆盖，避免用户环境里的 C 盘路径残留
    return env


def download_path(*parts: str) -> Path:
    """在 download_dir 下取一个路径并建好父目录。"""
    base = Path(os.environ.get("HSR_DOWNLOAD_DIR", r"D:\dulizhanziliao\deepseek\downloads"))
    p = base.joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def ensure_free_space(path: str | Path, need_bytes: int) -> None:
    """下载前检查剩余空间，避免下到一半把盘写满。"""
    import shutil

    free = shutil.disk_usage(str(Path(path).anchor or path)).free
    if free < need_bytes:
        raise OSError(
            f"{path} 所在磁盘剩余 {free / 1e9:.1f} GB，不足 {need_bytes / 1e9:.1f} GB"
        )
