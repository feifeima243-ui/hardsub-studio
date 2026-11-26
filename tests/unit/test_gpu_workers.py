"""显存探针与子进程 worker 的测试。"""

from __future__ import annotations

import pytest

from hardsub.runtime import workers
from hardsub.runtime.gpu import GpuMemory, describe, read_gpu_memory, wait_vram_free


# --------------------------------------------------------------------------- gpu


def test_gpu_memory_ratio() -> None:
    m = GpuMemory(index=0, used_mb=2000, free_mb=6000, total_mb=8000)
    assert m.used_ratio == pytest.approx(0.25)


def test_read_gpu_memory_returns_none_or_value() -> None:
    m = read_gpu_memory(0)
    if m is not None:
        assert m.total_mb > 0
        assert 0 <= m.used_mb <= m.total_mb
    else:
        assert describe(m) == "无法读取显存（无 nvidia-smi）"


def test_wait_vram_free_with_zero_need() -> None:
    ok, mem = wait_vram_free(0, timeout_s=2)
    assert ok is True


def test_wait_vram_free_times_out_on_absurd_need() -> None:
    ok, mem = wait_vram_free(10**9, timeout_s=0.5, poll_s=0.1)
    assert ok is False


def test_describe_formats() -> None:
    m = GpuMemory(index=0, used_mb=100, free_mb=900, total_mb=1000)
    assert "已用 100MB" in describe(m)


# --------------------------------------------------------------------------- workers


def test_worker_returns_value() -> None:
    res = workers.run_in_worker(workers._double, 21)
    assert res.ok is True
    assert res.value == 42


def test_worker_propagates_exception() -> None:
    res = workers.run_in_worker(workers._boom, 1)
    assert res.ok is False
    assert "intentional" in (res.error or "")
    assert res.traceback


def test_worker_timeout_terminates() -> None:
    res = workers.run_in_worker(workers._slow, 1, timeout_s=0.5)
    assert res.ok is False
    assert "超时" in (res.error or "")
