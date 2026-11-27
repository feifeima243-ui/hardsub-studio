"""appdirs 的路径规则测试（数据目录可切换、配置落在固定位置）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hardsub.runtime import appdirs


@pytest.fixture()
def fake_localappdata(tmp_path: Path, monkeypatch):
    """把 %LOCALAPPDATA% 指到临时目录，避免污染真实用户配置。"""
    base = tmp_path / "LocalAppData"
    base.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    monkeypatch.delenv(appdirs.ENV_DATA_HOME, raising=False)
    return base


def test_settings_file_is_fixed_location(fake_localappdata: Path) -> None:
    path = appdirs.settings_file()
    assert path.parent.parent == fake_localappdata
    assert path.name == "settings.json"


def test_env_override_wins(fake_localappdata: Path, tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "custom"
    monkeypatch.setenv(appdirs.ENV_DATA_HOME, str(target))
    assert appdirs.data_home() == target
    assert appdirs.runs_root() == target / "runs"
    assert appdirs.logs_root() == target / "logs"


def test_set_and_read_data_dir(fake_localappdata: Path, tmp_path: Path, monkeypatch) -> None:
    # pytest 的 tmp_path 本身带 "pytest-of-"，会被"测试路径防护"挡掉；
    # 这条测试只是想验证读写，先把防护关掉。
    monkeypatch.setattr(appdirs, "_TEST_MARKERS", ("__never__",))
    target = tmp_path / "我的数据"
    appdirs.set_data_dir(target)
    assert (target / "runs").is_dir()
    assert (target / "logs").is_dir()

    # 配置文件仍在默认位置（不能被"改目录"带走）
    saved = json.loads(appdirs.settings_file().read_text(encoding="utf-8"))
    assert saved["data_dir"] == str(target.resolve())

    assert appdirs.data_home() == target.resolve()


def test_default_when_no_settings(fake_localappdata: Path) -> None:
    assert appdirs.data_home() == appdirs.default_data_home()


def test_reset_removes_override(fake_localappdata: Path, tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "tempdir"
    appdirs.set_data_dir(target)
    monkeypatch.setenv(appdirs.ENV_DATA_HOME, str(target))

    appdirs.reset_data_dir()
    saved = json.loads(appdirs.settings_file().read_text(encoding="utf-8"))
    assert "data_dir" not in saved
    assert appdirs.data_home() == appdirs.default_data_home()


def test_corrupt_settings_is_ignored(fake_localappdata: Path) -> None:
    cfg = appdirs.settings_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("{not json", encoding="utf-8")
    assert appdirs.data_home() == appdirs.default_data_home()


def test_ensure_data_dirs_creates(fake_localappdata: Path, tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "ensured"
    monkeypatch.setenv(appdirs.ENV_DATA_HOME, str(target))
    home = appdirs.ensure_data_dirs()
    assert home == target
    assert (target / "runs").is_dir() and (target / "logs").is_dir()


def test_settings_with_bom_is_readable(fake_localappdata: Path, tmp_path: Path, monkeypatch) -> None:
    """记事本 / PowerShell 写出的带 BOM JSON 也必须能读（真实踩过的坑）。"""
    monkeypatch.setattr(appdirs, "_TEST_MARKERS", ("__never__",))
    target = tmp_path / "bomdata"
    target.mkdir()
    cfg = appdirs.settings_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"data_dir": str(target)})
    cfg.write_text(payload, encoding="utf-8-sig")

    assert appdirs.data_home() == target


def test_test_path_is_rejected(fake_localappdata: Path, tmp_path: Path) -> None:
    """跑测试时被写进真实配置的 Temp 路径必须被忽略，否则用户装好会看到 Temp 目录。"""
    bad = fake_localappdata / "Temp" / "pytest-of-1" / "case0" / "data"
    cfg = appdirs.settings_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"data_dir": str(bad)}), encoding="utf-8")

    assert appdirs.looks_like_test_path(bad) is True
    assert appdirs.data_home() == appdirs.default_data_home()


def test_apply_saved_settings_cleans_test_path(fake_localappdata: Path, tmp_path: Path) -> None:
    bad = fake_localappdata / "Temp" / "pytest-of-9" / "x"
    cfg = appdirs.settings_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"data_dir": str(bad)}), encoding="utf-8")

    appdirs.apply_saved_settings()
    assert appdirs.data_home() == appdirs.default_data_home()
    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert "data_dir" not in saved
