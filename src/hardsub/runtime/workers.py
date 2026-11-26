"""重模型子进程 worker：**spawn 隔离**，进程退出即释放 CUDA context。

为什么必须独立进程（M5 评审确认）：
- PyTorch 的 CUDA context 生命周期跟随进程，`del model; torch.cuda.empty_cache()`
  经常归还不了显存（缓存分配器 + 驱动层碎片）；
- ONNX Runtime 的 CUDA EP 同理；
- 父进程还要继续跑 ffmpeg/PIL，不能为了释放显存自杀。

接口保持极简：`run_in_worker(fn, payload)`，fn 必须可 pickle（模块级函数）。
"""

from __future__ import annotations

import multiprocessing as mp
import traceback
from dataclasses import dataclass
from typing import Any, Callable

CTX = "spawn"  # Windows 只有 spawn；显式写出来，避免以后在 Linux 上误用 fork


@dataclass
class WorkerResult:
    ok: bool
    value: Any = None
    error: str | None = None
    traceback: str | None = None


def _entry(fn: Callable[..., Any], payload: Any, queue) -> None:
    try:
        queue.put(WorkerResult(ok=True, value=fn(payload)))
    except Exception as exc:  # noqa: BLE001 - 任何异常都要带回父进程
        queue.put(
            WorkerResult(ok=False, error=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc())
        )


def run_in_worker(
    fn: Callable[[Any], Any],
    payload: Any = None,
    *,
    timeout_s: float | None = None,
    log=None,
) -> WorkerResult:
    """在独立进程里跑 fn(payload)，返回 WorkerResult；超时会终止进程并报错。"""
    ctx = mp.get_context(CTX)
    queue: Any = ctx.Queue()
    proc = ctx.Process(target=_entry, args=(fn, payload, queue), daemon=False)
    proc.start()
    try:
        if timeout_s is None:
            result: WorkerResult = queue.get()
        else:
            if not queue.empty() or True:
                result = queue.get(timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - queue.Empty / 超时
        proc.terminate()
        proc.join(timeout=10)
        return WorkerResult(ok=False, error=f"worker 超时或被终止: {type(exc).__name__}: {exc}")
    finally:
        proc.join(timeout=30)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=10)
    if log:
        log(f"worker 退出码 {proc.exitcode}（{fn.__name__}）")
    return result


# --------------------------------------------------------------------------- 测试/示例用


def _double(x: int) -> int:
    return x * 2


def _boom(_x: int) -> int:
    raise RuntimeError("intentional")


def _slow(_x: int) -> int:
    import time

    time.sleep(5)
    return 0
