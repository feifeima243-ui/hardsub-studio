"""P1.3：日志解析、权重进度、WebSocket 广播。"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.runtime.progress_hook import ProgressReporter
from hardsub.server.app import create_app
from hardsub.server.jobs import JobManager
from hardsub.server.progress import (
    STAGE_ORDER,
    WEIGHTS,
    ProgressTracker,
    global_pct,
    strip_log_prefix,
)
from hardsub.server.ws import Broadcaster


def _wait(pred, timeout: float = 15.0, tick: float = 0.02) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(tick)
    return False


# --------------------------------------------------------------------------- 权重


def test_weights_sum_to_one() -> None:
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


def test_weights_are_not_uniform() -> None:
    """擦除必须显著大于分段，否则进度条会前快后卡。"""
    assert WEIGHTS["s90_inpaint"] > WEIGHTS["s30_ocr"] * 5
    assert WEIGHTS["s40_segment"] < 0.005


def test_global_pct_bounds() -> None:
    assert global_pct(set(), None, 0.0) == 0.0
    assert global_pct(set(STAGE_ORDER), None, 0.0) == pytest.approx(1.0)


def test_global_pct_monotonic_through_stages() -> None:
    seen = [global_pct(set(), None, 0.0)]
    done: set[str] = set()
    for sid in STAGE_ORDER:
        seen.append(global_pct(done, sid, 0.5))
        seen.append(global_pct(done, sid, 1.0))
        done.add(sid)
    assert seen == sorted(seen)


# --------------------------------------------------------------------------- 解析


def test_strip_log_prefix() -> None:
    raw = "2026-11-25 22:21:52,894 INFO    [s30_ocr] 执行: 变更驱动 OCR（候选窗内加密）"
    assert strip_log_prefix(raw) == "[s30_ocr] 执行: 变更驱动 OCR（候选窗内加密）"


def test_tracker_stage_start_and_progress() -> None:
    tracker = ProgressTracker()

    class FakeJob:
        job_id = "j1"
        video_name = "a.mp4"
        run_dir = Path("runs/j1")
        error = None

        def elapsed(self):
            return 1.0

    job = FakeJob()
    msgs = tracker.feed(job, "log:[s20_detect] 执行: 候选区域检测（3fps 粗扫）")
    assert any(m["type"] == "stage" and m["stage"] == "s20_detect" for m in msgs)

    msgs = tracker.feed(job, "log:PROGRESS: 50/100")
    prog = next(m for m in msgs if m["type"] == "progress")
    assert prog["stage"] == "s20_detect"
    assert prog["stage_pct"] == 0.5
    assert 0 < prog["global_pct"] < 1

    # 进入下一个阶段时，上一个阶段应被记为完成
    tracker.feed(job, "log:[s30_ocr] 执行: 变更驱动 OCR")
    st = tracker.state_of(job.job_id)
    assert "s20_detect" in st.done
    assert st.current == "s30_ocr"


def test_tracker_cached_stage_counts_as_done() -> None:
    tracker = ProgressTracker()

    class J:
        job_id = "j2"
        video_name = "a.mp4"
        run_dir = Path("runs/j2")
        error = None

        def elapsed(self):
            return 0.0

    tracker.feed(J(), "log:[s00_probe] 缓存命中，跳过")
    assert "s00_probe" in tracker.state_of("j2").done


def test_tracker_ignores_noise_lines() -> None:
    tracker = ProgressTracker()

    class J:
        job_id = "j3"
        video_name = "a.mp4"
        run_dir = Path("runs/j3")
        error = None

        def elapsed(self):
            return 0.0

    msgs = tracker.feed(J(), "log:内存预算: 总 15.2 GB / 可用 4.3 GB")
    assert [m["type"] for m in msgs] == ["log"]


# --------------------------------------------------------------------------- 节流

def test_reporter_throttles_to_5_percent_buckets() -> None:
    lines: list[str] = []
    rep = ProgressReporter(lines.append, 100, step=0.05)
    for i in range(1, 101):
        rep.update(i)
    assert len(lines) == 20, f"应只打 20 条，实际 {len(lines)}"
    assert lines[-1] == "PROGRESS: 100/100"


def test_reporter_can_be_disabled() -> None:
    lines: list[str] = []
    rep = ProgressReporter(lines.append, 10, step=0.0)
    for i in range(10):
        rep.update()
    assert lines == []


# --------------------------------------------------------------------------- 广播


def test_broadcaster_fanout_from_thread() -> None:
    async def scenario() -> list[dict]:
        bc = Broadcaster()
        q = await bc.connect()
        threading.Thread(target=lambda: bc.publish({"type": "ping"})).start()
        return [await asyncio.wait_for(q.get(), timeout=2.0)]

    got = asyncio.run(scenario())
    assert got == [{"type": "ping"}]


def test_broadcaster_drops_when_full() -> None:
    async def scenario() -> int:
        bc = Broadcaster()
        q = await bc.connect()
        for i in range(300):
            bc._fanout({"i": i})  # 直接调用 fanout：在本循环线程里同步入队
        return q.qsize()

    size = asyncio.run(scenario())
    assert size <= 256


# --------------------------------------------------------------------------- WS 路由


@pytest.fixture()
def ws_client(tmp_path: Path):
    mgr = JobManager(
        runs_root=tmp_path / "runs",
        cwd=tmp_path,
        argv_builder=lambda job: [
            sys.executable, "-u", "-c",
            "print('[s90_inpaint] 执行: 擦除硬字幕', flush=True)\n"
            "print('PROGRESS: 50/100', flush=True)\n"
            "print('PROGRESS: 100/100', flush=True)\n",
        ],
    )
    app = create_app(runs_root=tmp_path / "runs", probe=False, job_manager=mgr)
    client = TestClient(app)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x")
    yield client, mgr, video
    mgr.shutdown()


def test_ws_sends_snapshot_on_connect(ws_client) -> None:
    client, _, _ = ws_client
    with client.websocket_connect("/ws/progress") as ws:
        first = ws.receive_json()
    assert first["type"] == "snapshot"
    assert first["jobs"] == []


def test_ws_receives_stage_and_progress(ws_client) -> None:
    """用后台线程抽消息，避免 receive_json() 在主线程无限阻塞。"""
    client, mgr, video = ws_client
    received: list[dict] = []
    stop = threading.Event()

    with client.websocket_connect("/ws/progress") as ws:
        received.append(ws.receive_json())  # snapshot 一定会立即到达
        client.post("/run", json={"video_path": str(video)})

        def pump() -> None:
            try:
                while not stop.is_set():
                    received.append(ws.receive_json())
            except Exception:  # noqa: BLE001 - 连接关闭即退出
                pass

        thread = threading.Thread(target=pump, daemon=True)
        thread.start()

        deadline = time.time() + 20
        while time.time() < deadline:
            has_progress = any(m["type"] == "progress" for m in received)
            has_done = any(m.get("state") == "done" for m in received)
            if has_progress and has_done:
                break
            time.sleep(0.05)
        stop.set()
        thread.join(timeout=2.0)

    types = {m["type"] for m in received}
    assert "stage" in types, f"未收到 stage 消息: {types}"
    assert "progress" in types, f"未收到 progress 消息: {types}"
    progress = [m for m in received if m["type"] == "progress"]
    assert all(0 <= m["global_pct"] <= 1 for m in progress)
    assert progress[-1]["global_pct"] >= progress[0]["global_pct"]
