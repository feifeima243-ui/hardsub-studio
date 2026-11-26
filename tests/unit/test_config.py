from __future__ import annotations

from pathlib import Path

import pytest

from hardsub.config import AppConfig, config_hash, load_config
from hardsub.errors import ConfigError

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_YAML = ROOT / "configs" / "default.yaml"


def test_default_yaml_loads_and_matches_model_defaults() -> None:
    cfg = load_config(DEFAULT_YAML)
    assert cfg.translate.target_lang == "en"
    assert cfg.ocr.backend == "rapidocr"
    assert cfg.inpaint.backend == "lama"
    assert cfg.review.required is True
    assert cfg.fonts.suggesters == []
    assert cfg.model_dump() == AppConfig().model_dump()


def test_shipped_yaml_has_no_unknown_keys() -> None:
    # 若 default.yaml 里出现模型不认识的键，这里会抛 ConfigError
    load_config(DEFAULT_YAML)


def test_unknown_key_rejected(tmp_path: Path) -> None:
    p = tmp_path / "bad.yaml"
    p.write_text("ocr:\n  unknown_option: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)


def test_override_applies() -> None:
    cfg = load_config(DEFAULT_YAML, ["ocr.min_conf=0.75", "inpaint.backend=sttn"])
    assert cfg.ocr.min_conf == pytest.approx(0.75)
    assert cfg.inpaint.backend == "sttn"


def test_override_bad_format() -> None:
    with pytest.raises(ConfigError):
        load_config(DEFAULT_YAML, ["ocr.min_conf"])


def test_override_unknown_key() -> None:
    with pytest.raises(ConfigError):
        load_config(DEFAULT_YAML, ["ocr.not_a_key=1"])


def test_validator_rejects_inconsistent_fps() -> None:
    with pytest.raises(ConfigError):
        load_config(DEFAULT_YAML, ["ocr.sample_fps_fine=1.0"])


def test_validator_rejects_overlap_ge_chunk() -> None:
    with pytest.raises(ConfigError):
        load_config(DEFAULT_YAML, ["inpaint.overlap_frames=30"])


def test_hash_changes_with_content_config() -> None:
    base = load_config(DEFAULT_YAML)
    changed = load_config(DEFAULT_YAML, ["ocr.min_conf=0.9"])
    assert config_hash(base) != config_hash(changed)


def test_hash_ignores_log_level() -> None:
    base = load_config(DEFAULT_YAML)
    noisy = load_config(DEFAULT_YAML, ["runtime.log_level=DEBUG"])
    assert config_hash(base) == config_hash(noisy)


def test_hash_ignores_runs_dir() -> None:
    base = load_config(DEFAULT_YAML)
    moved = load_config(DEFAULT_YAML, ["runtime.runs_dir=D:/other/runs"])
    assert config_hash(base) == config_hash(moved)


def test_hash_is_deterministic() -> None:
    a = load_config(DEFAULT_YAML)
    b = load_config(DEFAULT_YAML)
    assert config_hash(a) == config_hash(b)


def test_hash_color_override_is_string() -> None:
    """--set burnin.plate_color=#3A3A3A：YAML 会把它当注释，必须按字符串处理。"""
    from hardsub.config import load_config

    cfg = load_config(None, ["burnin.plate_color=#3A3A3A", "burnin.plate_alpha=200"])
    assert cfg.burnin.plate_color == "#3A3A3A"
    assert cfg.burnin.plate_alpha == 200
