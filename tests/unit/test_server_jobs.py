"""P1.2：JobManager 的单槽排队、取消、日志捕获（真实子进程，不 mock）。"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import pytest
from fastapi.testclient import TestClient

from hardsub.server.app import create_app
from hardsub.server.jobs import Job, JobManager

FAIL_TIMEOUT = 15.0


def _wait(pred: Callable[[], bool], timeout: float = FAIL_TIMEOUT, tick: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(tick)
    return False


def _script(lines: int = 3, sleep: float = 0.1) -> str:
    """生成一段"逐行打印 + 睡眠"的脚本，用来模拟长时间运行的流水线。"""
    return (
        "import time\n"
        f"for i in range({lines}):\n"
        "    print('L' + str(i), flush=True)\n"
        f"    time.sleep({sleep})\n"
    )


def _argv(lines: int = 3, sleep: float = 0.1):
    code = _script(lines, sleep)
    return lambda job: [sys.executable, "-u", "-c", code]


@pytest.fixture()
def video(tmp_path: Path) -> Path:
    p = tmp_path / "clip.mp4"
    p.write_bytes(b"\x00" * 32)
    return p


@pytest.fixture()
def manager(tmp_path: Path, video: Path):
    created: list[JobManager] = []

    def make(argv_builder=None) -> JobManager:
        mgr = JobManager(
            runs_root=tmp_path / "runs",
            argv_builder=argv_builder or _argv(3, 0.06),
            cwd=tmp_path,
        )
        created.append(mgr)
        return mgr

    yield make
    for m in created:
        m.shutdown()


# --------------------------------------------------------------------------- 单槽排队


def test_second_job_stays_queued(manager, video: Path) -> None:
    mgr = manager(_argv(lines=4, sleep=0.08))
    first = mgr.submit(video)
    second = mgr.submit(video)

    assert second.state == "queued"
    assert mgr.queue_position(second) == 1

    assert _wait(lambda: first.state in ("done", "failed"))
    assert first.state == "done"

    assert _wait(lambda: second.state in ("done", "failed"))
    assert second.state == "done"
    assert second.started_at is not None and first.finished_at is not None
    assert second.started_at >= first.finished_at - 0.05  # 严格串行


def test_queue_position_advances(manager, video: Path) -> None:
    mgr = manager(_argv(lines=3, sleep=0.05))
    a = mgr.submit(video)
    b = mgr.submit(video)
    c = mgr.submit(video)
    assert mgr.queue_position(b) == 1
    assert mgr.queue_position(c) == 2

    assert _wait(lambda: b.state == "running")
    # b 开始跑后，c 变成下一个
    assert _wait(lambda: c.state in ("running", "done", "queued"))
    assert mgr.queue_position(a) is None


# --------------------------------------------------------------------------- 取消


def test_cancel_running_kills_process(manager, video: Path) -> None:
    mgr = manager(_argv(lines=100, sleep=0.1))  # 约 10s，足够被取消
    job = mgr.submit(video)
    assert _wait(lambda: job.state == "running")
    assert job.proc is not None

    assert mgr.cancel(job.job_id) is True
    assert _wait(lambda: job.state == "cancelled")
    assert job.proc.poll() is not None, "子进程必须已退出"
    assert job.finished_at is not None


def test_cancel_queued_never_starts(manager, video: Path) -> None:
    mgr = manager(_argv(lines=6, sleep=0.06))
    first = mgr.submit(video)
    second = mgr.submit(video)
    assert _wait(lambda: first.state == "running")

    assert mgr.cancel(second.job_id) is True
    assert second.state == "cancelled"
    assert second.proc is None  # 根本没启动

    assert _wait(lambda: first.state == "done")
    assert second.proc is None


def test_cancel_finished_job_returns_false(manager, video: Path) -> None:
    mgr = manager(_argv(lines=1, sleep=0.01))
    job = mgr.submit(video)
    assert _wait(lambda: job.state == "done")
    assert mgr.cancel(job.job_id) is False


def test_cancel_unknown_returns_false(manager) -> None:
    mgr = manager()
    assert mgr.cancel("nope") is False


# --------------------------------------------------------------------------- 日志与失败


def test_log_lines_captured(manager, video: Path) -> None:
    mgr = manager(_argv(lines=4, sleep=0.01))
    job = mgr.submit(video)
    assert _wait(lambda: job.state in ("done", "failed"))
    assert list(job.log)[:4] == ["L0", "L1", "L2", "L3"]
    assert job.returncode == 0
    assert job.run_id == job.run_dir.name


def test_nonzero_exit_marks_failed(manager, video: Path) -> None:
    mgr = manager(lambda job: [sys.executable, "-u", "-c", "import sys; print('boom'); sys.exit(3)"])
    job = mgr.submit(video)
    assert _wait(lambda: job.state in ("done", "failed"))
    assert job.state == "failed"
    assert job.returncode == 3
    assert "退出码 3" in (job.error or "")
    assert "boom" in job.log


def test_missing_video_rejected(manager, tmp_path: Path) -> None:
    mgr = manager()
    with pytest.raises(FileNotFoundError):
        mgr.submit(tmp_path / "nope.mp4")


def test_cancel_kills_grandchild_process(manager, video: Path) -> None:
    """taskkill /T 的意义：流水线派生的 ffmpeg 孙进程也必须一起消失。"""
    if sys.platform != "win32":  # pragma: no cover
        pytest.skip("仅 Windows 验证进程树")
    code = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-u', '-c', 'import time; time.sleep(120)'])\n"
        "print('CHILD ' + str(p.pid), flush=True)\n"
        "time.sleep(120)\n"
    )
    mgr = manager(lambda job: [sys.executable, "-u", "-c", code])
    job = mgr.submit(video)
    assert _wait(lambda: any(line.startswith("CHILD ") for line in job.log))
    child_pid = next(line.split()[1] for line in job.log if line.startswith("CHILD "))
    assert _alive(int(child_pid)), "孙进程应先存在"

    assert mgr.cancel(job.job_id) is True
    assert _wait(lambda: job.state == "cancelled")
    assert _wait(lambda: not _alive(int(child_pid)), timeout=10), "孙进程应被 /T 一并杀掉"


def _alive(pid: int) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):  # pragma: no cover
        return False
    return str(pid) in (out.stdout or "")


# --------------------------------------------------------------------------- HTTP


@pytest.fixture()
def api(tmp_path: Path, video: Path):
    mgr = JobManager(runs_root=tmp_path / "runs", argv_builder=_argv(lines=60, sleep=0.1), cwd=tmp_path)
    app = create_app(runs_root=tmp_path / "runs", probe=False, job_manager=mgr)
    client = TestClient(app)
    yield client, mgr, video
    mgr.shutdown()


def test_api_run_and_list(api) -> None:
    client, mgr, video = api
    r = client.post("/run", json={"video_path": str(video)})
    assert r.status_code == 202
    body = r.json()
    assert body["state"] in ("queued", "running")
    assert body["video_name"] == "clip.mp4"

    listing = client.get("/jobs").json()
    assert listing["total"] == 1
    assert listing["jobs"][0]["job_id"] == body["job_id"]


def test_api_run_missing_video(api) -> None:
    client, _, _ = api
    r = client.post("/run", json={"video_path": "D:/nope/missing.mp4"})
    assert r.status_code == 400


def test_api_job_not_found(api) -> None:
    client, _, _ = api
    assert client.get("/jobs/does-not-exist").status_code == 404
    assert client.post("/cancel/does-not-exist").status_code == 404


def test_api_cancel_running(api) -> None:
    client, mgr, video = api
    job_id = client.post("/run", json={"video_path": str(video)}).json()["job_id"]
    assert _wait(lambda: client.get(f"/jobs/{job_id}").json()["state"] == "running")

    r = client.post(f"/cancel/{job_id}")
    assert r.status_code == 200
    assert r.json()["state"] == "cancelled"

    # 已结束的任务再取消 → 409
    assert client.post(f"/cancel/{job_id}").status_code == 409


def test_running_event_only_after_proc_ready(manager, video: Path) -> None:
    """回归：state="running" 必须在 Popen 之后置位。

    之前 running 先于 Popen 置位，取消落在 proc is None 的窗口会被吞掉，
    进程照跑完再标成 cancelled。
    """
    mgr = manager(_argv(lines=2, sleep=0.05))
    seen: list[tuple[str, object]] = []
    mgr.set_event_sink(lambda job, ev: seen.append((ev.split(":")[0], job.proc)))
    job = mgr.submit(video)
    assert _wait(lambda: job.state in ("done", "failed", "cancelled"), timeout=15)
    running = [proc for kind, proc in seen if kind == "running"]
    assert running, "应至少发出一次 running 事件"
    assert all(proc is not None for proc in running), "running 事件发出时 proc 必须已就绪"
