"""打包后的唯一入口：靠参数分流到 GUI / 流水线 / 服务。

为什么需要它：冻结成 exe 后 ``sys.executable`` 就是 exe 本身，
```python -m hardsub.cli`` 这种调用不再成立。所有"用当前解释器跑子进程"的地方
（launcher 起后端、JobManager 跑流水线）都必须改成"用 exe 自己加一个子命令"。
"""

from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path


def app_home() -> Path:
    """冻结后是 exe 所在目录；开发时是仓库根。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def ensure_streams(home: Path) -> None:
    """console=False 的 exe 没有 stdout/stderr，`print()` 会直接抛异常。

    这里把它们兜底到一个日志文件，既避免崩溃，又留下可排查的痕迹。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    from hardsub.runtime.appdirs import logs_root

    logdir = logs_root()
    try:
        logdir.mkdir(parents=True, exist_ok=True)
        stream = open(logdir / "desktop.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def _cuda_check() -> int:
    """自检：能否真的建出带 CUDAExecutionProvider 的 ORT session。

    退出码：0=GPU 可用，3=回退 CPU，4=模型缺失。
    """
    from hardsub.runtime import cuda
    from hardsub.runtime.appdirs import data_home

    print(cuda.describe(), flush=True)

    model = Path(os.environ.get("HSR_LAMA_MODEL", "")) if os.environ.get("HSR_LAMA_MODEL") else None
    if model is None or not model.exists():
        from hardsub.config import load_config
        from hardsub.runtime.paths import prepare_env

        cfg = load_config(None)
        prepare_env(cfg.paths)
        candidate = Path(cfg.paths.models_dir) / "lama" / "lama_fp32.onnx"
        model = candidate
    if not model.exists():
        print(f"模型不存在: {model}", flush=True)
        print(f"数据目录: {data_home()}", flush=True)
        return 4

    import onnxruntime as ort

    cuda.preload_nvidia_dlls()
    sess = ort.InferenceSession(str(model), providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
    providers = sess.get_providers()
    print(f"providers={providers}", flush=True)
    return 0 if "CUDAExecutionProvider" in providers else 3


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    home = app_home()
    os.chdir(home)  # tools/ 等程序资源仍相对 exe 解析
    try:
        from hardsub.runtime.appdirs import apply_saved_settings

        apply_saved_settings()   # 用户自定义的数据目录要在开日志之前生效
    except Exception:  # noqa: BLE001
        pass
    ensure_streams(home)

    # CUDA/cuDNN 必须先于 onnxruntime 加载（进程级 DLL 搜索路径）
    try:
        from hardsub.runtime.cuda import preload_nvidia_dlls

        preload_nvidia_dlls()
    except Exception:  # noqa: BLE001
        pass

    args = list(sys.argv[1:] if argv is None else argv)

    if args[:1] == ["--cuda-check"]:
        return _cuda_check()

    if args[:1] == ["--run-pipeline"]:
        # 内部约定：exe --run-pipeline run -i xxx --run-dir yyy
        sys.argv = [sys.argv[0]] + args[1:]
        from hardsub.cli import app

        app()
        return 0

    if args[:1] == ["--serve"]:
        import uvicorn

        from hardsub.server.app import create_app

        rest = args[1:]
        port = 8765
        if "--port" in rest:
            port = int(rest[rest.index("--port") + 1])
        uvicorn.run(create_app(probe=True), host="127.0.0.1", port=port, log_level="info")
        return 0

    from hardsub.desktop_launcher import main as launch

    return launch(args)


if __name__ == "__main__":
    raise SystemExit(main())
