"""P0 回归：烧录阶段必须保留音频；数据目录可热切换。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.server.app import create_app
from hardsub.stages.burnin import _has_audio, _mux_audio

FFMPEG = Path("tools/bin/ffmpeg/bin/ffmpeg.exe")
pytestmark = pytest.mark.skipif(not FFMPEG.exists(), reason="需要内置 ffmpeg")


def _run(*args: str) -> None:
    subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=60)


@pytest.fixture()
def clips(tmp_path: Path) -> dict[str, Path]:
    """生成 0.5s 的"纯视频"和"带音频"两段素材。"""
    video_only = tmp_path / "video_only.mp4"
    with_audio = tmp_path / "with_audio.mp4"
    _run("-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.5", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_only))
    _run(
        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.5",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
        "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(with_audio),
    )
    return {"video": video_only, "audio": with_audio}


def test_mux_audio_restores_track(tmp_path: Path, clips: dict[str, Path]) -> None:
    """P0 回归：视频流 + 源音轨 → 成片必须带声音。"""
    out = tmp_path / "final.mp4"
    ok = _mux_audio(clips["video"], clips["audio"], out)
    assert ok is True
    assert out.exists() and out.stat().st_size > 0
    assert _has_audio(out) is True


def test_mux_audio_without_source_audio_is_not_fatal(tmp_path: Path, clips: dict[str, Path]) -> None:
    """源视频本来就没音轨时，不能因为 -map 失败而把整个阶段搞挂。"""
    out = tmp_path / "final_silent.mp4"
    ok = _mux_audio(clips["video"], clips["video"], out)
    assert ok is False          # 产物没有音轨
    assert out.exists()         # 但成片仍然生成


def test_has_audio_detects(tmp_path: Path, clips: dict[str, Path]) -> None:
    assert _has_audio(clips["audio"]) is True
    assert _has_audio(clips["video"]) is False


# --------------------------------------------------------------------------- 数据目录


def test_data_dir_endpoint_switches_runs_root(tmp_path: Path, monkeypatch) -> None:
    # 该端点会写真实 %LOCALAPPDATA%\hardsub-studio\settings.json，测试必须隔离
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.delenv("HSR_DATA_HOME", raising=False)
    runs = tmp_path / "runs0"
    app = create_app(runs_root=runs, probe=False)
    client = TestClient(app)

    target = tmp_path / "新数据"
    resp = client.post("/config/data-dir", params={"path": str(target)})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert Path(body["runs_root"]) == target / "runs"
    assert (target / "runs").is_dir()

    # /history 立刻跟着走（GUI 刷新后看不到旧目录的内容）
    assert client.get("/history").json()["runs_root"] == str(target / "runs")


def test_data_dir_endpoint_rejects_unwritable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.delenv("HSR_DATA_HOME", raising=False)
    app = create_app(runs_root=tmp_path / "runs0", probe=False)
    client = TestClient(app)

    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")     # 同名文件，mkdir 必然失败

    resp = client.post("/config/data-dir", params={"path": str(blocker / "sub")})
    assert resp.status_code == 400
    assert "不可写" in resp.json()["detail"] or "目录" in resp.json()["detail"]


def test_semi_transparent_mode_is_configured() -> None:
    from hardsub.config import load_config

    cfg = load_config(None)
    assert cfg.burnin.mode == "inpaint"          # 默认仍是 AI 擦除
    assert 0 <= cfg.burnin.plate_alpha <= 255
