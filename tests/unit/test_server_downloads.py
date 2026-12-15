"""主线二-2：DownloadManager + /download 端点测试（fake downloader，不联网）。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from hardsub.backends.downloader.yt_dlp import DownloadCancelled, DownloadError
from hardsub.orchestrator.stage import Stage
from hardsub.server.app import create_app
from hardsub.server.downloads import (
    DownloadManager,
    validate_video_file,
)
from hardsub.server.jobs import JobManager
from hardsub.server.ws import Broadcaster, make_ws_router


# --------------------------------------------------------------------------- helpers


def _wait(predicate, timeout: float = 6.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class FakeBroadcaster:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self._lock = threading.Lock()

    def publish(self, message: dict) -> None:
        with self._lock:
            self.messages.append(message)

    def of_type(self, kind: str) -> list[dict]:
        with self._lock:
            return [m for m in self.messages if m.get("type") == kind]


def _ok_downloader(calls: list, *, size: int = 1024, progress: list[float] | None = None, cookie_log=None):
    def fake(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        calls.append(url)
        if cookie_log is not None:
            cookie_log.append(cookie_mode)
        name = url.rstrip("/").rsplit("/", 1)[-1] or "video"
        path = Path(outdir) / f"{name}.mp4"
        if progress_cb:
            for pct in (progress if progress is not None else [0.5, 1.0]):
                progress_cb({
                    "status": "downloading", "downloaded_bytes": int(pct * 100),
                    "total_bytes": 100, "percent": pct, "speed": 10.0, "eta": 1.0,
                    "filename": str(path) + ".part",
                })
        path.write_bytes(b"\x00" * size)
        return path

    return fake


@pytest.fixture()
def make_manager(tmp_path: Path):
    managers: list[DownloadManager] = []

    def make(**kwargs):
        broadcaster = kwargs.pop("broadcaster", None) or FakeBroadcaster()
        downloads_root = kwargs.pop("downloads_root", tmp_path / "downloads")
        mgr = DownloadManager(downloads_root, broadcaster=broadcaster, **kwargs)
        managers.append(mgr)
        return mgr, broadcaster, Path(downloads_root)

    yield make
    for mgr in managers:
        mgr.shutdown(timeout=2)


# --------------------------------------------------------------------------- 基础流程


def test_submit_queued_running_done(make_manager, tmp_path: Path) -> None:
    calls: list[str] = []
    mgr, broadcaster, root = make_manager(downloader=_ok_downloader(calls), validator=lambda p: (True, ""))
    task = mgr.submit("https://example.com/video1")
    assert task.state == "queued"
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "done")
    dto = mgr.get(task.download_id)
    assert dto["state"] == "done"
    assert dto["downloaded_path"] and Path(dto["downloaded_path"]).is_file()
    assert Path(dto["downloaded_path"]).parent == root
    assert dto["filename"] == "video1.mp4"
    assert dto["percent"] == 1.0
    assert calls == ["https://example.com/video1"]

    types = [m["type"] for m in broadcaster.messages]
    assert "download_job" in types
    assert "download_progress" in types
    assert "download_done" in types
    job_states = [m["state"] for m in broadcaster.of_type("download_job")]
    assert job_states[0] == "queued" and "running" in job_states
    done = broadcaster.of_type("download_done")[-1]
    assert done["downloaded_path"] == dto["downloaded_path"]
    assert done["filename"] == "video1.mp4"


def test_dto_does_not_expose_cookie_mode(make_manager) -> None:
    cookies: list = []
    mgr, broadcaster, _ = make_manager(
        downloader=_ok_downloader([], cookie_log=cookies), validator=lambda p: (True, ""),
    )
    task = mgr.submit("https://example.com/v2", cookie_mode="chrome")
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "done")
    assert cookies == ["chrome"], "cookie_mode 应传给 downloader"
    dto = mgr.get(task.download_id)
    assert "cookie_mode" not in dto
    dumped = json.dumps(dto, ensure_ascii=False).lower()
    assert "chrome" not in dumped
    for msg in broadcaster.messages:
        assert "cookie_mode" not in msg
        assert "chrome" not in json.dumps(msg, ensure_ascii=False).lower()


# --------------------------------------------------------------------------- 并发 / 队列


class _BlockingFirstDownloader:
    """第一个任务阻塞直到被取消或 release；后面的任务立即完成。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.first_started = threading.Event()
        self.release = threading.Event()

    def __call__(self, url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        self.calls.append(url)
        if len(self.calls) == 1:
            self.first_started.set()
            while not self.release.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("下载已取消")
                time.sleep(0.01)
        name = url.rstrip("/").rsplit("/", 1)[-1] or "video"
        path = Path(outdir) / f"{name}.mp4"
        path.write_bytes(b"\x00" * 512)
        return path


def test_concurrency_queue_and_cancel_advances(make_manager) -> None:
    dl = _BlockingFirstDownloader()
    mgr, broadcaster, _ = make_manager(
        downloader=dl, validator=lambda p: (True, ""), max_concurrent=1,
    )
    tasks = [mgr.submit(f"https://example.com/v{i}") for i in range(1, 4)]
    assert _wait(lambda: dl.first_started.is_set())
    assert mgr.get(tasks[0].download_id)["state"] == "running"
    assert mgr.get(tasks[1].download_id)["state"] == "queued"
    assert mgr.get(tasks[2].download_id)["state"] == "queued"
    assert mgr.get(tasks[1].download_id)["queue_position"] == 0
    assert mgr.get(tasks[2].download_id)["queue_position"] == 1

    mgr.cancel(tasks[0].download_id)
    assert _wait(lambda: mgr.get(tasks[0].download_id)["state"] == "cancelled")
    assert _wait(lambda: mgr.get(tasks[1].download_id)["state"] == "done")
    assert _wait(lambda: mgr.get(tasks[2].download_id)["state"] == "done")
    assert mgr.get(tasks[1].download_id)["state"] == "done"
    assert mgr.get(tasks[2].download_id)["state"] == "done"


def test_concurrency_is_clamped(tmp_path: Path) -> None:
    mgr = DownloadManager(tmp_path / "d", max_concurrent=5, downloader=_ok_downloader([]), validator=lambda p: (True, ""))
    try:
        assert mgr.max_concurrent == 2
    finally:
        mgr.shutdown(timeout=2)
    mgr2 = DownloadManager(tmp_path / "d2", max_concurrent=0, downloader=_ok_downloader([]), validator=lambda p: (True, ""))
    try:
        assert mgr2.max_concurrent == 1
    finally:
        mgr2.shutdown(timeout=2)


# --------------------------------------------------------------------------- 进度节流


def test_progress_is_throttled(make_manager) -> None:
    percents = [round(i / 100, 2) for i in range(101)]  # 101 个高频事件
    mgr, broadcaster, _ = make_manager(
        downloader=_ok_downloader([], progress=percents), validator=lambda p: (True, ""),
    )
    task = mgr.submit("https://example.com/progress")
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "done")
    progress_msgs = broadcaster.of_type("download_progress")
    assert 2 <= len(progress_msgs) <= 30, f"101 个事件应被节流，实际 {len(progress_msgs)} 条"
    percents_seen = [m["percent"] for m in progress_msgs]
    assert percents_seen == sorted(percents_seen)
    for msg in progress_msgs:
        assert {"download_id", "percent", "downloaded_bytes", "total_bytes", "speed", "eta", "status"} <= set(msg)
        assert msg["stage"] if "stage" in msg else True


# --------------------------------------------------------------------------- 失败路径


def test_download_failure_sets_failed_chinese(make_manager) -> None:
    def boom(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        raise RuntimeError("socket exploded")

    mgr, broadcaster, _ = make_manager(downloader=boom, validator=lambda p: (True, ""))
    task = mgr.submit("https://example.com/fail")
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "failed")
    dto = mgr.get(task.download_id)
    assert "下载失败" in dto["error"]
    errors = broadcaster.of_type("download_error")
    assert errors and "下载失败" in errors[-1]["error"]


def test_download_error_message_preserved(make_manager) -> None:
    def drm(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        raise DownloadError("该视频受 DRM 保护，本工具不支持 DRM 内容，无法下载")

    mgr, _, _ = make_manager(downloader=drm, validator=lambda p: (True, ""))
    task = mgr.submit("https://example.com/drm")
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "failed")
    assert "DRM" in mgr.get(task.download_id)["error"]


def test_ffprobe_unreadable_marks_failed_and_removes_file(make_manager) -> None:
    def fake_ok(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        path = Path(outdir) / "bad.mp4"
        path.write_bytes(b"not a real video at all")
        return path

    mgr, _, root = make_manager(
        downloader=fake_ok,
        validator=lambda p: validate_video_file(p, ffprobe="ffprobe", runner=_fake_run(returncode=1)),
    )
    task = mgr.submit("https://example.com/bad")
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "failed")
    dto = mgr.get(task.download_id)
    assert "无法被识别为视频" in dto["error"]
    assert not (root / "bad.mp4").exists(), "不可读文件应被清理"


def _fake_run(*, returncode: int = 0, stdout: str = "", stderr: str = ""):
    def run(*args, **kwargs):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    return run


def test_empty_file_marks_failed(make_manager) -> None:
    def empty(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        path = Path(outdir) / "empty.mp4"
        path.write_bytes(b"")
        return path

    # 使用默认 validator：0 字节在校验 ffprobe 之前就被拒绝（不调用外部程序）
    mgr, _, root = make_manager(downloader=empty)
    task = mgr.submit("https://example.com/empty")
    assert _wait(lambda: (mgr.get(task.download_id) or {}).get("state") == "failed")
    assert "0 字节" in mgr.get(task.download_id)["error"]
    assert not (root / "empty.mp4").exists()


def test_validate_video_file_success_and_audio_only(tmp_path: Path) -> None:
    good = tmp_path / "good.mp4"
    good.write_bytes(b"\x00" * 64)
    ok_stdout = json.dumps({"streams": [{"codec_type": "video"}]})
    ok, why = validate_video_file(good, ffprobe="ffprobe", runner=_fake_run(stdout=ok_stdout))
    assert ok is True and why == ""

    audio_only = json.dumps({"streams": [{"codec_type": "audio"}]})
    ok2, why2 = validate_video_file(good, ffprobe="ffprobe", runner=_fake_run(stdout=audio_only))
    assert ok2 is False and "不是视频" in why2


# --------------------------------------------------------------------------- 取消


def test_cancel_queued_task(make_manager) -> None:
    dl = _BlockingFirstDownloader()
    mgr, broadcaster, root = make_manager(downloader=dl, validator=lambda p: (True, ""), max_concurrent=1)
    first = mgr.submit("https://example.com/one")
    assert _wait(lambda: dl.first_started.is_set())
    second = mgr.submit("https://example.com/two")
    assert mgr.get(second.download_id)["state"] == "queued"
    mgr.cancel(second.download_id)
    assert mgr.get(second.download_id)["state"] == "cancelled"
    dl.release.set()
    assert _wait(lambda: mgr.get(first.download_id)["state"] == "done")
    assert mgr.get(second.download_id)["state"] == "cancelled"
    assert len(dl.calls) == 1, "被取消的排队任务不应开始下载"
    cancelled = [m for m in broadcaster.of_type("download_job") if m.get("state") == "cancelled"]
    assert cancelled


def test_cancel_running_cleans_part_and_keeps_other_files(make_manager) -> None:
    root_holder: dict[str, Path] = {}

    def canceller(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        root_holder["root"] = Path(outdir)
        (Path(outdir) / "video.mp4.part").write_bytes(b"\x00" * 128)
        (Path(outdir) / "video.mp4.ytdl").write_bytes(b"\x00" * 16)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("下载已取消")
            time.sleep(0.01)

    kept = threading.Event()

    mgr, broadcaster, root = make_manager(downloader=canceller, validator=lambda p: (True, ""))
    root.mkdir(parents=True, exist_ok=True)
    keep = root / "keep.mp4"
    keep.write_bytes(b"already-done")
    task = mgr.submit("https://example.com/long")
    assert _wait(lambda: canceller_started(mgr, task.download_id, root))
    mgr.cancel(task.download_id)
    assert mgr.get(task.download_id)["state"] == "cancelled"
    assert _wait(lambda: not (root / "video.mp4.part").exists() and not (root / "video.mp4.ytdl").exists())
    assert keep.is_file() and keep.read_bytes() == b"already-done"
    assert any(m.get("state") == "cancelled" for m in broadcaster.of_type("download_job"))


def canceller_started(mgr, download_id: str, root: Path) -> bool:
    state = (mgr.get(download_id) or {}).get("state")
    return state == "running" and (root / "video.mp4.part").exists()


# --------------------------------------------------------------------------- HTTP 层


def _api(tmp_path: Path, *, dl_kwargs: dict | None = None, with_jobs: bool = False):
    calls: list[str] = []
    broadcaster_holder: dict[str, FakeBroadcaster] = {}
    mgr = DownloadManager(
        tmp_path / "downloads",
        downloader=(dl_kwargs or {}).get("downloader") or _ok_downloader(calls),
        validator=(dl_kwargs or {}).get("validator") or (lambda p: (True, "")),
        max_concurrent=(dl_kwargs or {}).get("max_concurrent", 1),
    )
    job_mgr = None
    if with_jobs:
        job_mgr = JobManager(
            runs_root=tmp_path / "runs",
            argv_builder=lambda job: [sys.executable, "-u", "-c", "import time; time.sleep(0.4)"],
            cwd=tmp_path,
        )
    app = create_app(
        runs_root=tmp_path / "runs", probe=False, job_manager=job_mgr, download_manager=mgr,
    )
    broadcaster_holder["b"] = app.state.broadcaster
    return TestClient(app), mgr, job_mgr, calls, broadcaster_holder


def test_api_download_flow_and_validation(tmp_path: Path) -> None:
    client, mgr, _, calls, _ = _api(tmp_path)
    try:
        # 非法 URL → 400，不入队
        r = client.post("/download", json={"url": "file:///C:/x.mp4"})
        assert r.status_code == 400 and "不支持的链接协议" in r.json()["detail"]
        # 非法 cookie_mode → 400
        r = client.post("/download", json={"url": "https://example.com/v", "cookie_mode": "safari"})
        assert r.status_code == 400
        assert "safari" not in r.json()["detail"]
        # 客户端传 outdir / ydl_opts → 拒绝（extra=forbid）
        r = client.post("/download", json={"url": "https://example.com/v", "outdir": "C:/evil"})
        assert r.status_code == 422
        r = client.post("/download", json={"url": "https://example.com/v", "ydl_opts": {"outtmpl": "x"}})
        assert r.status_code == 422
        assert calls == []

        # 正常提交
        r = client.post("/download", json={"url": "https://example.com/clip"})
        assert r.status_code == 202
        body = r.json()
        assert body["state"] == "queued"
        download_id = body["download_id"]
        assert "cookie_mode" not in body and "outdir" not in body
        assert r.json().get("queue_position") == 0

        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "done")
        dto = client.get(f"/downloads/{download_id}").json()
        assert dto["filename"] == "clip.mp4"
        assert Path(dto["downloaded_path"]).parent == tmp_path / "downloads"
        assert dto["error"] is None

        listed = client.get("/downloads").json()
        assert listed["total"] == 1 and listed["downloads"][0]["download_id"] == download_id

        # 未知 id
        assert client.get("/downloads/nope").status_code == 404
        assert client.post("/downloads/nope/cancel").status_code == 404
        # 已结束取消 → 409
        assert client.post(f"/downloads/{download_id}/cancel").status_code == 409
        # 单数别名也支持
        assert client.post(f"/download/{download_id}/cancel").status_code == 409
    finally:
        mgr.shutdown(timeout=2)


def test_downloads_not_in_history(tmp_path: Path) -> None:
    client, mgr, _, _, _ = _api(tmp_path)
    try:
        r = client.post("/download", json={"url": "https://example.com/clip2"})
        download_id = r.json()["download_id"]
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "done")
        history = client.get("/history").json()
        assert history["runs"] == []
        # 下载目录在数据目录 downloads/ 下，runs/ 不存在新 run
        assert (tmp_path / "downloads" / "clip2.mp4").is_file()
        assert not (tmp_path / "runs").exists() or list((tmp_path / "runs").iterdir()) == []
    finally:
        mgr.shutdown(timeout=2)


def test_download_does_not_block_job_manager(tmp_path: Path) -> None:
    release = threading.Event()

    def slow_download(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        while not release.is_set():
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("下载已取消")
            time.sleep(0.01)
        path = Path(outdir) / "slow.mp4"
        path.write_bytes(b"\x00" * 256)
        return path

    client, mgr, job_mgr, _, _ = _api(tmp_path, dl_kwargs={"downloader": slow_download}, with_jobs=True)
    try:
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00" * 32)
        run_resp = client.post("/run", json={"video_path": str(video)})
        assert run_resp.status_code == 202
        job_id = run_resp.json()["job_id"]

        dl_resp = client.post("/download", json={"url": "https://example.com/slow"})
        assert dl_resp.status_code == 202
        download_id = dl_resp.json()["download_id"]
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "running")

        # 下载被阻塞期间，处理任务照常完成
        assert _wait(lambda: client.get(f"/jobs/{job_id}").json()["state"] == "done", timeout=10)
        assert client.get(f"/downloads/{download_id}").json()["state"] == "running", "下载不应被处理任务打乱"
        release.set()
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "done")
    finally:
        release.set()
        mgr.shutdown(timeout=2)
        if job_mgr is not None:
            job_mgr.shutdown(timeout=2)


# --------------------------------------------------------------------------- WS


def test_ws_download_messages_and_snapshot(tmp_path: Path) -> None:
    client, mgr, _, _, _ = _api(tmp_path)
    try:
        with client.websocket_connect("/ws/progress") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot"
            assert snapshot["jobs"] == []
            assert snapshot["downloads"] == []

            r = client.post("/download", json={"url": "https://example.com/wsclip"})
            assert r.status_code == 202
            seen: list[dict] = []
            deadline = time.time() + 6
            while time.time() < deadline:
                msg = ws.receive_json()
                seen.append(msg)
                if msg.get("type") == "download_done":
                    break
            types = {m.get("type") for m in seen}
            assert "download_job" in types
            assert "download_progress" in types
            assert "download_done" in types
            done = next(m for m in seen if m["type"] == "download_done")
            assert done["filename"] == "wsclip.mp4"
            assert Path(done["downloaded_path"]).is_file()
    finally:
        mgr.shutdown(timeout=2)


def test_ws_snapshot_includes_download_tasks_on_reconnect(tmp_path: Path) -> None:
    release = threading.Event()

    def slow(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        while not release.is_set():
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("x")
            time.sleep(0.01)
        path = Path(outdir) / "snap.mp4"
        path.write_bytes(b"\x00" * 64)
        return path

    client, mgr, _, _, _ = _api(tmp_path, dl_kwargs={"downloader": slow})
    try:
        r = client.post("/download", json={"url": "https://example.com/snap"})
        download_id = r.json()["download_id"]
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "running")
        with client.websocket_connect("/ws/progress") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"
            ids = [d["download_id"] for d in snap["downloads"]]
            assert download_id in ids
            assert snap["downloads"][0]["state"] in ("running", "queued", "done", "failed", "cancelled")
    finally:
        release.set()
        mgr.shutdown(timeout=2)


def test_ws_snapshot_downloads_provider_error_does_not_break() -> None:
    from fastapi import FastAPI

    broadcaster = Broadcaster()
    app = FastAPI()
    app.include_router(make_ws_router(
        broadcaster,
        lambda: [{"job_id": "j1"}],
        downloads_provider=lambda: (_ for _ in ()).throw(RuntimeError("dl snapshot boom")),
    ))
    client = TestClient(app)
    with client.websocket_connect("/ws/progress") as ws:
        snap = ws.receive_json()
        assert snap["jobs"] == [{"job_id": "j1"}]
        assert snap["downloads"] == []
        assert "dl snapshot boom" in snap.get("downloads_error", "")


def test_cancel_endpoint_returns_409_for_finished(tmp_path: Path) -> None:
    client, mgr, _, _, _ = _api(tmp_path)
    try:
        r = client.post("/download", json={"url": "https://example.com/fast"})
        download_id = r.json()["download_id"]
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "done")
        r2 = client.post(f"/downloads/{download_id}/cancel")
        assert r2.status_code == 409
        assert "已结束" in r2.json()["detail"]
    finally:
        mgr.shutdown(timeout=2)


def test_cancel_job_does_not_affect_download(tmp_path: Path) -> None:
    """取消处理任务不影响独立下载（下载继续到完成）。"""
    release = threading.Event()

    def slow_download(url, outdir, *, progress_cb=None, cancel_event=None, cookie_mode=None):
        while not release.is_set():
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("x")
            time.sleep(0.01)
        path = Path(outdir) / "indep.mp4"
        path.write_bytes(b"\x00" * 64)
        return path

    job_mgr = JobManager(
        runs_root=tmp_path / "runs",
        argv_builder=lambda job: [sys.executable, "-u", "-c", "import time; time.sleep(10)"],
        cwd=tmp_path,
    )
    mgr = DownloadManager(tmp_path / "downloads", downloader=slow_download, validator=lambda p: (True, ""))
    app = create_app(runs_root=tmp_path / "runs", probe=False, job_manager=job_mgr, download_manager=mgr)
    client = TestClient(app)
    try:
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00" * 16)
        run_resp = client.post("/run", json={"video_path": str(video)})
        job_id = run_resp.json()["job_id"]
        dl_resp = client.post("/download", json={"url": "https://example.com/indep"})
        download_id = dl_resp.json()["download_id"]
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "running")
        # 取消处理任务
        client.post(f"/cancel/{job_id}")
        assert _wait(lambda: client.get(f"/jobs/{job_id}").json()["state"] == "cancelled", timeout=10)
        # 下载不受影响，仍为 running；释放后正常完成
        assert client.get(f"/downloads/{download_id}").json()["state"] == "running"
        release.set()
        assert _wait(lambda: client.get(f"/downloads/{download_id}").json()["state"] == "done")
    finally:
        release.set()
        mgr.shutdown(timeout=2)
        job_mgr.shutdown(timeout=2)
