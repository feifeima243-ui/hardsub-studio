from __future__ import annotations

import json

from typer.testing import CliRunner

from hardsub import __version__
from hardsub.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_doctor_json_shape() -> None:
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["version"] == __version__
    hw = payload["hardware"]
    for key in ("os", "python", "cpu", "ram_total_gb", "gpus", "torch", "disk_free_gb"):
        assert key in hw
    assert "ffmpeg" in payload
    assert "capable_of_burn" in payload["ffmpeg"]
    for key in ("python_311", "in_venv", "nvidia_gpu", "torch_cuda", "ffmpeg_ready"):
        assert key in payload["checks"]


def test_doctor_human_output() -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "环境体检" in result.stdout
    assert "Python" in result.stdout


def test_stage_list() -> None:
    result = runner.invoke(app, ["stage", "list"])
    assert result.exit_code == 0
    assert "s00_probe" in result.stdout
    assert "s110_burnin" in result.stdout


def test_run_requires_input() -> None:
    result = runner.invoke(app, ["run"])
    assert result.exit_code == 2


def test_run_demo_end_to_end(tmp_path) -> None:
    run_dir = tmp_path / "demo_run"
    result = runner.invoke(app, ["run", "--demo", "--run-dir", str(run_dir)])
    assert result.exit_code == 0, result.stdout
    assert (run_dir / "manifest.json").exists()
    assert (run_dir / "stages" / "d20_report" / "report.md").exists()


def test_run_demo_second_call_is_cached(tmp_path) -> None:
    run_dir = tmp_path / "demo_run"
    runner.invoke(app, ["run", "--demo", "--run-dir", str(run_dir)])
    result = runner.invoke(app, ["run", "--demo", "--run-dir", str(run_dir)])
    assert result.exit_code == 0
    assert "跳过 3 个" in result.stdout


def test_stage_run_unknown(tmp_path) -> None:
    run_dir = tmp_path / "demo_run"
    runner.invoke(app, ["run", "--demo", "--run-dir", str(run_dir)])
    result = runner.invoke(app, ["stage", "run", "s99_nope", "--run-dir", str(run_dir)])
    assert result.exit_code == 2
