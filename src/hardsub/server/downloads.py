"""下载任务管理（v1.2 主线二-2）。

与 JobManager **完全独立**：
- 不占处理流水线的单槽，不阻塞 S00~S120；
- 不创建 run 目录、不写 manifest，不出现在 /history；
- 下载目录固定为 `<数据目录>/downloads`（由 app 传入，API 不接受客户端目录）。

并发：默认 1，最大 2（构造参数钳制在 1..2）；超出排队，DTO 里给 queue_position
（= 前面还有几个排队任务，0 表示下一个就轮到它，与 JobManager.queue_position 语义一致）。

事件经 Broadcaster 以独立类型推送（不破坏现有处理任务消息）：
- download_job     状态变化（queued / running / cancelled）
- download_progress 进度（节流：≥5% 或 ≥0.5s 才发一次）
- download_done    完成（带 downloaded_path / filename）
- download_error   失败（带中文 error）

安全：
- URL 校验复用 downloader.validate_url，非法直接抛（HTTP 层转 400），不进队列；
- cookie_mode 只接受 chrome/edge/firefox；响应/事件/log 不包含浏览器名或 Cookie；
- API 层只接收 url + cookie_mode，不接受 outdir / ydl_opts 等参数（schema extra=forbid）。
"""

from __future__ import annotations

import json
import logging
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..backends.downloader import yt_dlp as downloader
from ..backends.downloader.yt_dlp import (
    DownloadCancelled,
    DownloadError,
    normalize_cookie_mode,
    validate_url,
)

logger = logging.getLogger(__name__)

MAX_CONCURRENT_LIMIT = 2
PROGRESS_MIN_INTERVAL_S = 0.5
PROGRESS_MIN_PERCENT = 0.05


class DownloadNotFound(KeyError):
    """下载任务不存在。"""


class DownloadFinished(Exception):
    """任务已结束（done / failed / cancelled），不能再取消。"""


# --------------------------------------------------------------------------- ffprobe 校验


def _default_ffprobe() -> str | None:
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[3]
    for rel in ("tools/bin/ffmpeg/bin/ffprobe.exe", "tools/bin/ffprobe.exe", "ffprobe.exe"):
        candidate = base / rel
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffprobe")


def validate_video_file(
    path: str | Path,
    *,
    ffprobe: str | None = None,
    runner: Callable[..., Any] | None = None,
    timeout: int = 30,
) -> tuple[bool, str]:
    """下载文件的落盘 + ffprobe 可读性校验，返回 (ok, 中文原因)。

    检查顺序：存在 → 可读打开并关闭 → 大小 > 0 → ffprobe 能解析出视频流。
    """
    p = Path(path)
    if not p.is_file():
        return False, "下载的文件不存在"
    try:
        size = p.stat().st_size
    except OSError as exc:
        return False, f"无法读取下载的文件：{exc}"
    if size <= 0:
        return False, "下载的文件为空（0 字节），可能下载被中断或站点返回异常"
    try:
        with p.open("rb") as fh:  # 确保文件已写完、句柄已关闭可读
            fh.read(1)
    except OSError as exc:
        return False, f"下载的文件无法读取（可能仍被占用）：{exc}"

    exe = ffprobe or _default_ffprobe()
    if not exe:
        return False, "找不到 ffprobe，无法校验下载文件是否为视频"
    run = runner or subprocess.run
    try:
        proc = run(
            [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"ffprobe 校验失败：{type(exc).__name__}: {exc}"
    if getattr(proc, "returncode", 1) != 0:
        stderr = (getattr(proc, "stderr", "") or "").strip()[:160]
        return False, f"下载的文件无法被识别为视频（ffprobe 失败：{stderr or '无输出'}）"
    try:
        data = json.loads(getattr(proc, "stdout", "") or "{}")
    except ValueError:
        return False, "下载的文件无法被识别为视频（ffprobe 输出无法解析）"
    streams = data.get("streams") if isinstance(data, dict) else None
    if not any(isinstance(s, dict) and s.get("codec_type") == "video" for s in (streams or [])):
        return False, "下载的文件不是视频（未找到视频流）"
    return True, ""


# --------------------------------------------------------------------------- 任务模型


@dataclass
class DownloadTask:
    download_id: str
    url: str
    cookie_mode: str | None
    seq: int
    state: str = "queued"  # queued | running | done | failed | cancelled
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    downloaded_path: str | None = None
    filename: str | None = None
    percent: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    speed: float | None = None
    eta: float | None = None
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)


def _human_error(exc: Exception) -> str:
    if isinstance(exc, DownloadError):
        message = str(exc).strip()
        if message:
            return message[:400]
    message = f"下载失败：{type(exc).__name__}: {exc}".strip()
    return message[:400] or "下载失败（未知错误）"


def _snapshot_names(outdir: Path) -> set[str]:
    try:
        return {p.name for p in outdir.iterdir()}
    except OSError:
        return set()


class DownloadManager:
    def __init__(
        self,
        downloads_root: str | Path,
        *,
        broadcaster: Any = None,
        downloader: Callable[..., Path] | None = None,
        validator: Callable[[Path], tuple[bool, str]] | None = None,
        max_concurrent: int = 1,
        progress_interval_s: float = PROGRESS_MIN_INTERVAL_S,
        progress_step: float = PROGRESS_MIN_PERCENT,
    ) -> None:
        self.downloads_root = Path(downloads_root)
        self._broadcaster = broadcaster
        self._downloader = downloader or downloader_module_default()
        self._validator = validator or validate_video_file
        try:
            concurrency = int(max_concurrent)
        except (TypeError, ValueError):
            concurrency = 1
        self.max_concurrent = max(1, min(MAX_CONCURRENT_LIMIT, concurrency))
        self._progress_interval_s = float(progress_interval_s)
        self._progress_step = float(progress_step)
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._tasks: dict[str, DownloadTask] = {}
        self._lock = threading.RLock()
        self._seq = 0
        self._stopping = False
        self._workers = [
            threading.Thread(target=self._worker, name=f"hsr-download-{i}", daemon=True)
            for i in range(self.max_concurrent)
        ]
        for worker in self._workers:
            worker.start()

    # ------------------------------------------------------------------ 配置/事件

    def set_broadcaster(self, broadcaster: Any) -> None:
        self._broadcaster = broadcaster

    def set_root(self, downloads_root: str | Path) -> None:
        with self._lock:
            self.downloads_root = Path(downloads_root)

    def _publish(self, message: dict[str, Any]) -> None:
        broadcaster = self._broadcaster
        if broadcaster is None:
            return
        try:
            broadcaster.publish(message)
        except Exception:  # noqa: BLE001 - 广播异常不能影响下载任务
            logger.exception("下载事件广播失败")

    def _queue_position(self, task: DownloadTask) -> int | None:
        if task.state != "queued":
            return None
        with self._lock:
            return sum(
                1 for other in self._tasks.values()
                if other.state == "queued" and other.seq < task.seq
            )

    def _dto(self, task: DownloadTask) -> dict[str, Any]:
        """对外 DTO：**不含 cookie_mode/浏览器名**。"""
        return {
            "download_id": task.download_id,
            "state": task.state,
            "url": task.url,
            "filename": task.filename,
            "downloaded_path": task.downloaded_path,
            "error": task.error,
            "percent": round(float(task.percent or 0.0), 4),
            "downloaded_bytes": int(task.downloaded_bytes or 0),
            "total_bytes": task.total_bytes,
            "speed": task.speed,
            "eta": task.eta,
            "queue_position": self._queue_position(task),
            "created_at": task.created_at,
            "started_at": task.started_at,
            "finished_at": task.finished_at,
        }

    def _emit_job(self, task: DownloadTask) -> None:
        self._publish({"type": "download_job", **self._dto(task)})

    # ------------------------------------------------------------------ 对外 API

    def submit(self, url: str, *, cookie_mode: str | None = None) -> DownloadTask:
        """校验 URL/Cookie 并入队；校验失败抛 ``InvalidUrlError``/``DownloadError``。"""
        clean_url = validate_url(url)
        cookie = normalize_cookie_mode(cookie_mode)
        with self._lock:
            self._seq += 1
            task = DownloadTask(
                download_id=uuid.uuid4().hex[:12],
                url=clean_url,
                cookie_mode=cookie,
                seq=self._seq,
            )
            self._tasks[task.download_id] = task
            dto = self._dto(task)
        self._publish({"type": "download_job", **dto})
        self._queue.put(task.download_id)
        return task

    def get(self, download_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(download_id)
            if task is None:
                return None
            return self._dto(task)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            tasks = sorted(self._tasks.values(), key=lambda t: t.seq, reverse=True)
            return [self._dto(t) for t in tasks]

    def snapshot(self) -> list[dict[str, Any]]:
        return self.list()

    def cancel(self, download_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(download_id)
            if task is None:
                raise DownloadNotFound(download_id)
            if task.state in ("done", "failed", "cancelled"):
                raise DownloadFinished(task.state)
            task._cancel.set()
            already_cancelled = task.state == "cancelled"
            if task.state == "queued":
                task.state = "cancelled"
                task.finished_at = time.time()
            elif task.state == "running":
                # 立即对外呈现 cancelled（下载器在下一个 hook 处会中断，worker 不再改状态）
                task.state = "cancelled"
                task.finished_at = time.time()
            dto = self._dto(task)
        if not already_cancelled:
            self._publish({"type": "download_job", **dto})
        return dto

    def shutdown(self, timeout: float = 5.0) -> None:
        self._stopping = True
        with self._lock:
            for task in self._tasks.values():
                if task.state in ("queued", "running"):
                    task._cancel.set()
        for _ in self._workers:
            self._queue.put(None)
        for worker in self._workers:
            worker.join(timeout=timeout)

    # ------------------------------------------------------------------ worker

    def _worker(self) -> None:
        while True:
            download_id = self._queue.get()
            if download_id is None:
                return
            with self._lock:
                task = self._tasks.get(download_id)
                if task is None or self._stopping or task.state != "queued":
                    continue
                task.state = "running"
                task.started_at = time.time()
                task.percent = 0.0
                dto = self._dto(task)
            self._publish({"type": "download_job", **dto})
            try:
                self._run_task(task)
            except Exception:  # noqa: BLE001 - 线程不能死
                logger.exception("下载 worker 异常（download_id=%s）", task.download_id)
                self._finish_failed(task, "下载失败（内部错误），请查看日志")

    def _run_task(self, task: DownloadTask) -> None:
        root = self.downloads_root
        root.mkdir(parents=True, exist_ok=True)
        before = _snapshot_names(root)
        last_emit = [0.0]
        last_pct = [-1.0]

        def on_progress(event: dict[str, Any]) -> None:
            percent = event.get("percent")
            percent = float(percent) if isinstance(percent, (int, float)) else 0.0
            percent = max(0.0, min(1.0, percent))
            with self._lock:
                task.percent = percent
                downloaded = event.get("downloaded_bytes")
                task.downloaded_bytes = int(downloaded) if isinstance(downloaded, int) else 0
                total = event.get("total_bytes")
                task.total_bytes = int(total) if isinstance(total, int) else None
                task.speed = event.get("speed") if isinstance(event.get("speed"), (int, float)) else None
                task.eta = event.get("eta") if isinstance(event.get("eta"), (int, float)) else None
            now = time.monotonic()
            first = last_pct[0] < 0
            if (
                first
                or (now - last_emit[0]) >= self._progress_interval_s
                or (percent - last_pct[0]) >= self._progress_step
                or event.get("status") == "finished"
            ):
                last_emit[0] = now
                last_pct[0] = percent
                self._publish({
                    "type": "download_progress",
                    "download_id": task.download_id,
                    "percent": round(percent, 4),
                    "downloaded_bytes": task.downloaded_bytes,
                    "total_bytes": task.total_bytes,
                    "speed": task.speed,
                    "eta": task.eta,
                    "status": event.get("status") or "downloading",
                })

        def cancelled() -> bool:
            return task._cancel.is_set() or task.state == "cancelled"

        try:
            if cancelled():
                raise DownloadCancelled("下载已取消")
            path = self._downloader(
                task.url,
                root,
                progress_cb=on_progress,
                cancel_event=task._cancel,
                cookie_mode=task.cookie_mode,
            )
            if cancelled():
                _safe_unlink(Path(path) if path is not None else None)
                raise DownloadCancelled("下载已取消")
            if path is None:
                raise DownloadError("下载完成但未返回文件路径")
            path = Path(path)
            ok, why = self._validator(path)
            if not ok:
                _safe_unlink(path)
                raise DownloadError(why or "下载的文件不是可识别的视频")
            if cancelled():
                _safe_unlink(path)
                raise DownloadCancelled("下载已取消")
            with self._lock:
                if task.state == "cancelled":
                    _safe_unlink(path)
                    raise DownloadCancelled("下载已取消")
                task.state = "done"
                task.percent = 1.0
                task.finished_at = time.time()
                task.downloaded_path = str(path)
                task.filename = path.name
                dto = self._dto(task)
            self._publish({
                "type": "download_done",
                "download_id": task.download_id,
                "state": "done",
                "downloaded_path": dto["downloaded_path"],
                "filename": dto["filename"],
                "percent": 1.0,
                "downloaded_bytes": dto["downloaded_bytes"],
                "total_bytes": dto["total_bytes"],
            })
        except DownloadCancelled:
            self._cleanup_partial(before)
            self._mark_cancelled(task)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_partial(before)
            if cancelled():
                self._mark_cancelled(task)
            else:
                self._finish_failed(task, _human_error(exc))

    def _cleanup_partial(self, before: set[str]) -> None:
        """清理本次下载产生的临时/半成品（只动新出现且带临时后缀的文件）。"""
        root = self.downloads_root
        try:
            entries = list(root.iterdir())
        except OSError:
            return
        for p in entries:
            if not p.is_file() or p.name in before:
                continue
            low = p.name.lower()
            if low.endswith((".part", ".ytdl", ".temp")) or ".part-frag" in low:
                _safe_unlink(p)

    def _mark_cancelled(self, task: DownloadTask) -> None:
        emit = False
        with self._lock:
            if task.state != "cancelled":
                task.state = "cancelled"
                task.finished_at = time.time()
                emit = True
            dto = self._dto(task)
        if emit:
            self._publish({"type": "download_job", **dto})

    def _finish_failed(self, task: DownloadTask, message: str) -> None:
        with self._lock:
            task.state = "failed"
            task.error = message
            task.finished_at = time.time()
            dto = self._dto(task)
        self._publish({
            "type": "download_error",
            "download_id": task.download_id,
            "state": "failed",
            "error": message,
        })
        _ = dto


def downloader_module_default() -> Callable[..., Path]:
    """默认下载器（模块级函数，便于测试替换）。"""
    return downloader.download


def _safe_unlink(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass
