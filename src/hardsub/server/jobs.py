"""任务管理：单槽队列 + 子进程 + 可靠取消（P1.2）。

三条硬约束（Windows 实测）：

1. **无缓冲**：子进程用 ``python -u`` 且 ``PYTHONUNBUFFERED=1``，否则 stdout 攒成一大块，
   前端 WebSocket 看到的日志会一顿一顿地跳。
2. **杀进程树**：``CREATE_NEW_PROCESS_GROUP`` + ``taskkill /F /T /PID``，
   连流水线派生的 ffmpeg 子进程一起干掉，避免显存与文件句柄泄漏。
3. **单槽**：GPU 与 Ollama 是独占资源，同一时刻只允许一个任务真正运行；
   其余任务停在 ``queued``，前端显示"排队中"。

为什么用子进程而不是线程：CUDA 上下文随进程退出才彻底释放（与 M5 的阶段级驻留一致），
而且取消是确定性的——杀进程比中断 Python 线程可靠一个量级。
"""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

JobState = Literal["queued", "running", "done", "failed", "cancelled"]

_CREATIONFLAGS = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0


@dataclass
class Job:
    job_id: str
    video_path: str
    run_dir: Path
    overrides: list[str] = field(default_factory=list)
    extra_args: list[str] = field(default_factory=list)
    # 仅注入子进程环境（例如云端 API Key），不进命令行、不落盘
    env_extra: dict[str, str] = field(default_factory=dict)
    seq: int = 0
    state: JobState = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    returncode: int | None = None
    error: str | None = None
    run_id: str | None = None
    log: deque[str] = field(default_factory=lambda: deque(maxlen=4000))
    proc: subprocess.Popen | None = field(default=None, repr=False)
    cancel_requested: bool = False

    @property
    def video_name(self) -> str:
        return Path(self.video_path).name

    def elapsed(self) -> float | None:
        if self.started_at is None:
            return None
        end = self.finished_at if self.finished_at is not None else time.time()
        return round(end - self.started_at, 1)


def default_argv(job: Job) -> list[str]:
    """默认：用当前解释器跑 ``hsr run``（同一 venv，同一套依赖）。

    冻结成 exe 后没有独立解释器，改为 ``exe --run-pipeline run ...``，
    由 packaging/entry.py 分流回 CLI。
    """
    if getattr(sys, "frozen", False):
        argv = [sys.executable, "--run-pipeline", "run", "-i", job.video_path,
                "--run-dir", str(job.run_dir)]
        for item in job.overrides:
            argv += ["--set", item]
        return argv

    argv = [
        sys.executable,
        "-u",
        "-m",
        "hardsub.cli",
        "run",
        "-i",
        job.video_path,
        "--run-dir",
        str(job.run_dir),
    ]
    for item in job.overrides:
        argv += ["--set", item]
    argv += list(job.extra_args)
    return argv


logger = logging.getLogger(__name__)


class JobManager:
    """单槽任务管理器。线程安全，可被 FastAPI 多 worker 线程同时访问。"""

    def __init__(
        self,
        *,
        runs_root: str | Path,
        argv_builder: Callable[[Job], list[str]] | None = None,
        cwd: str | Path | None = None,
        on_event: Callable[[Job, str], None] | None = None,
    ) -> None:
        self.runs_root = Path(runs_root)
        self._argv_builder = argv_builder or default_argv
        self._cwd = str(cwd) if cwd else None
        self._on_event = on_event
        self._queue: queue.Queue[Job | None] = queue.Queue()
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._seq = 0
        self._stopping = False
        self._worker = threading.Thread(target=self._loop, name="hsr-job-worker", daemon=True)
        self._worker.start()

    def set_event_sink(self, sink: Callable[[Job, str], None] | None) -> None:
        """允许应用层在构造之后挂广播回调（测试注入的 manager 也能接）。"""
        self._on_event = sink

    # ------------------------------------------------------------------ 对外 API

    def submit(
        self,
        video_path: str | Path,
        *,
        run_dir: str | Path | None = None,
        overrides: list[str] | None = None,
        extra_args: list[str] | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> Job:
        video = Path(video_path).expanduser()
        if not video.is_file():
            raise FileNotFoundError(f"视频不存在: {video}")

        if run_dir is not None:
            target = Path(run_dir)
        else:
            target = self.runs_root / f"{time.strftime('%Y%m%d_%H%M%S')}_{video.stem}"
            suffix = 1
            while target.exists():
                suffix += 1
                target = self.runs_root / f"{time.strftime('%Y%m%d_%H%M%S')}_{video.stem}_{suffix}"

        with self._lock:
            # Windows 的 time.time() 分辨率约 15.6ms，连续 submit 会拿到相同时间戳，
            # 所以排序与排队名次一律用自增序号，时间戳只用于展示。
            self._seq += 1
            job = Job(
                job_id=uuid.uuid4().hex[:12],
                video_path=str(video),
                run_dir=target,
                overrides=list(overrides or []),
                extra_args=list(extra_args or []),
                env_extra=dict(env_extra or {}),
                seq=self._seq,
            )
            self._jobs[job.job_id] = job
        self._emit(job, "queued")
        self._queue.put(job)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        return sorted(jobs, key=lambda j: j.seq, reverse=True)

    def queue_position(self, job: Job) -> int | None:
        """前面还有几个未结束的任务（含正在运行的那个）；0 表示下一个就轮到它。

        不在排队状态时返回 None。
        """
        if job.state != "queued":
            return None
        with self._lock:
            ahead = [
                j for j in self._jobs.values()
                if j.state in ("queued", "running") and j.seq < job.seq
            ]
        return len(ahead)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None:
            return False
        with self._lock:
            if job.state == "queued":
                job.cancel_requested = True
                job.state = "cancelled"
                job.finished_at = time.time()
                self._emit(job, "cancelled")
                return True
            if job.state != "running":
                return False
            job.cancel_requested = True
        self._kill_tree(job)
        return True

    def shutdown(self, timeout: float = 5.0) -> None:
        self._stopping = True
        for job in self.list():
            if job.state in ("queued", "running"):
                self.cancel(job.job_id)
        self._queue.put(None)
        self._worker.join(timeout=timeout)

    # ------------------------------------------------------------------ 内部

    def _emit(self, job: Job, kind: str, line: str | None = None) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(job, kind if line is None else f"{kind}:{line}")
        except Exception as exc:  # noqa: BLE001 - 事件回调不能影响主流程，但必须留痕
            # 同类异常只记一次（避免每行日志都触发一堆堆栈）；
            # 首次用 logger.exception 保留完整堆栈与原因。
            key = (type(exc).__name__, str(exc)[:120])
            if not hasattr(self, "_event_errors_seen"):
                self._event_errors_seen = set()
            if key in self._event_errors_seen:
                return
            self._event_errors_seen.add(key)
            logger.exception(
                "事件回调异常（job=%s kind=%s）：%s: %s；同类错误之后不再重复记录",
                job.job_id, kind, type(exc).__name__, exc,
            )

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            if job is None or self._stopping:
                return
            if job.state == "cancelled":
                continue
            try:
                self._execute(job)
            except Exception as exc:  # noqa: BLE001 - 线程不能死
                with self._lock:
                    job.state = "failed"
                    job.error = f"{type(exc).__name__}: {exc}"
                    job.finished_at = time.time()
                self._emit(job, "failed")

    def _execute(self, job: Job) -> None:
        argv = self._argv_builder(job)
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        # 取消可能落在任何时刻：queued 时取消会直接变成 cancelled，此时不要启动进程
        with self._lock:
            if job.state == "cancelled" or job.cancel_requested:
                return

        try:
            job.run_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            with self._lock:
                job.state = "failed"
                job.error = f"无法创建 run 目录: {exc}"
                job.finished_at = time.time()
            self._emit(job, "failed")
            return

        # mkdir 期间用户可能点了取消
        with self._lock:
            if job.state == "cancelled" or job.cancel_requested:
                if job.state != "cancelled":
                    job.state = "cancelled"
                    job.finished_at = time.time()
                return

        if job.env_extra:
            env = {**env, **job.env_extra}
        proc = subprocess.Popen(
            argv,
            cwd=self._cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_CREATIONFLAGS,
        )

        # 关键：state="running" 必须在 proc 就绪之后才置位。
        # 否则"运行中"这个状态会有一个 proc is None 的窗口，取消落进去会被吞掉，
        # 进程照常跑完，最后才被标记为已取消。
        emitted_state: str | None = None
        with self._lock:
            job.proc = proc
            was_cancelled = job.state == "cancelled"
            if job.cancel_requested:
                if not was_cancelled:
                    job.state = "cancelled"
                    job.finished_at = time.time()
                already_cancelled = True
            else:
                already_cancelled = False
                job.state = "running"
                job.started_at = time.time()
        if already_cancelled:
            # 取消发生在 Popen 之前：进程刚起来就杀掉，避免白跑
            self._kill_tree(job)
            if not was_cancelled:
                self._emit(job, "cancelled")
                emitted_state = "cancelled"
        else:
            self._emit(job, "running")

        assert proc.stdout is not None
        for line in proc.stdout:
            text = line.rstrip("\r\n")
            if not text:
                continue
            job.log.append(text)
            self._emit(job, "log", text)

        rc = proc.wait()
        with self._lock:
            job.returncode = rc
            job.finished_at = time.time()
            if job.cancel_requested:
                job.state = "cancelled"
            elif rc == 0:
                job.state = "done"
                job.run_id = job.run_dir.name
            else:
                job.state = "failed"
                job.error = f"hsr run 退出码 {rc}"
        if job.state != emitted_state:
            self._emit(job, job.state)

    def _kill_tree(self, job: Job) -> None:
        proc = job.proc
        if proc is None:
            return
        if proc.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=15,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            proc.kill()
        except OSError:
            pass
