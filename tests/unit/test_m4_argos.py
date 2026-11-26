"""Argos 后端测试：只验证接口兼容与降级语义，不跑真实翻译（需要 stanza/torch）。"""

from __future__ import annotations

import sys
import types

import pytest

from hardsub.backends.translate import TranslateBackend
from hardsub.backends.translate.argos import ArgosBackend, ArgosUnavailable
from hardsub.backends.translate.base import TranslateItem


def test_satisfies_protocol() -> None:
    assert isinstance(ArgosBackend(), TranslateBackend)


def test_available_returns_false_without_package(monkeypatch) -> None:
    """环境里没装 argostranslate 时要返回 False，不能抛异常。"""
    monkeypatch.setitem(sys.modules, "argostranslate", None)
    monkeypatch.setitem(sys.modules, "argostranslate.package", None)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", None)
    ok, why = ArgosBackend().available()
    assert ok is False
    assert why


def test_available_true_when_language_pair_installed(monkeypatch) -> None:
    pkg = types.SimpleNamespace(
        get_installed_packages=lambda: [types.SimpleNamespace(from_code="zh", to_code="en")],
    )
    tr = types.SimpleNamespace(translate=lambda text, a, b: f"EN {text}")
    monkeypatch.setitem(sys.modules, "argostranslate", types.ModuleType("argostranslate"))
    monkeypatch.setitem(sys.modules, "argostranslate.package", pkg)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", tr)
    ok, why = ArgosBackend().available()
    assert ok is True
    assert "zh->en" in why


def test_translate_applies_spacing_and_clamp(monkeypatch) -> None:
    pkg = types.SimpleNamespace(
        get_installed_packages=lambda: [types.SimpleNamespace(from_code="zh", to_code="en")],
    )
    tr = types.SimpleNamespace(translate=lambda text, a, b: f"blue   sapphire  {text}")
    monkeypatch.setitem(sys.modules, "argostranslate", types.ModuleType("argostranslate"))
    monkeypatch.setitem(sys.modules, "argostranslate.package", pkg)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", tr)

    be = ArgosBackend(max_chars=24)
    out = be.translate([TranslateItem("s0001", "蓝宝石")])
    assert len(out) == 1
    assert "  " not in out[0], "连续空格必须被压成一个"
    assert len(out[0]) <= 24


def test_translate_raises_when_pair_missing(monkeypatch) -> None:
    pkg = types.SimpleNamespace(get_installed_packages=lambda: [])
    tr = types.SimpleNamespace(translate=lambda *a: "x")
    monkeypatch.setitem(sys.modules, "argostranslate", types.ModuleType("argostranslate"))
    monkeypatch.setitem(sys.modules, "argostranslate.package", pkg)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", tr)
    with pytest.raises(ArgosUnavailable):
        ArgosBackend().translate([TranslateItem("s0001", "你好")])


def test_ensure_package_reports_network_failure(monkeypatch) -> None:
    def boom():
        raise RuntimeError("raw.githubusercontent.com unreachable")

    pkg = types.SimpleNamespace(update_package_index=boom, get_available_packages=lambda: [])
    tr = types.SimpleNamespace()
    monkeypatch.setitem(sys.modules, "argostranslate", types.ModuleType("argostranslate"))
    monkeypatch.setitem(sys.modules, "argostranslate.package", pkg)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", tr)
    with pytest.raises(ArgosUnavailable, match="语言包安装失败"):
        ArgosBackend().ensure_package()
