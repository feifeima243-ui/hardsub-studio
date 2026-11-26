from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from hardsub.errors import ToolchainError
from hardsub.runtime import toolchain


def _fake_tree(tools_dir: Path) -> Path:
    exe = tools_dir / "bin" / "ffmpeg" / "bin" / "ffmpeg.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"\x00")
    (exe.parent / "ffprobe.exe").write_bytes(b"\x00")
    return exe


def test_find_bundled_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("HSR_FFMPEG", raising=False)
    exe = _fake_tree(tmp_path)
    found = toolchain.find_ffmpeg(None, tmp_path)
    assert found is not None
    assert found.source == "toolchain"
    assert found.exe == exe
    assert found.probe is not None


def test_explicit_path_wins(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("HSR_FFMPEG", raising=False)
    _fake_tree(tmp_path)
    other = tmp_path / "custom" / "ffmpeg.exe"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"\x00")
    found = toolchain.find_ffmpeg(str(other), tmp_path)
    assert found is not None and found.source == "config" and found.exe == other


def test_explicit_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(ToolchainError):
        toolchain.find_ffmpeg(str(tmp_path / "nope.exe"), tmp_path)


def test_env_var_used(tmp_path: Path, monkeypatch) -> None:
    other = tmp_path / "env" / "ffmpeg.exe"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"\x00")
    monkeypatch.setenv("HSR_FFMPEG", str(other))
    found = toolchain.find_ffmpeg(None, tmp_path / "empty")
    assert found is not None and found.source == "env"


def test_no_ffmpeg_returns_none(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("HSR_FFMPEG", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert toolchain.find_ffmpeg(None, tmp_path / "empty") is None


def test_install_requires_network_flag(tmp_path: Path) -> None:
    with pytest.raises(ToolchainError, match="allow-network"):
        toolchain.install_ffmpeg(tmp_path, allow_network=False)


def test_probe_caps_on_missing_binary_raises(tmp_path: Path) -> None:
    with pytest.raises(ToolchainError):
        toolchain.probe_caps(tmp_path / "ffmpeg.exe")


def test_builds_have_https_urls() -> None:
    for build in toolchain.BUILDS.values():
        assert build.url.startswith("https://")
        assert build.min_size > 0
