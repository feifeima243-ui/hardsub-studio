"""应用目录约定：程序目录与用户数据目录**必须分开**，且数据目录可由用户指定。

规则：
- **程序目录**（exe、_internal、tools）：安装目录，只读；
- **数据目录**（runs、logs）：默认 ``%LOCALAPPDATA%\\hardsub-studio``，可被用户改到任意盘；
- 源码运行时两者都指向仓库根，保持原有开发体验。

自定义数据目录怎么记住：配置本身不能存在"被改之后"的目录里，
所以 **settings.json 永远放在默认位置**（``%LOCALAPPDATA%\\hardsub-studio\\settings.json``），
启动时先读它，再决定 data_home。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_DIR_NAME = "hardsub-studio"
ENV_DATA_HOME = "HSR_DATA_HOME"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_home() -> Path:
    """程序所在目录：冻结时是 exe 目录，源码时是仓库根。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def _localappdata() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / APP_DIR_NAME


# 出现这些片段的路径一定是"跑测试时被写进来的"，绝不能当真
_TEST_MARKERS = ("pytest-of-", "pytest-", "\\Temp\\", "/Temp/", "\\tmp\\", "/tmp/")


def looks_like_test_path(path: str | Path) -> bool:
    text = str(path)
    return any(marker in text for marker in _TEST_MARKERS)


def _saved_data_dir() -> str:
    """settings.json 里的 data_dir 必须是字符串；坏类型当作没设置。"""
    value = _read_settings().get("data_dir")
    return value.strip() if isinstance(value, str) else ""


def settings_file() -> Path:
    """配置文件**始终**在默认位置，否则改完目录就找不回来了。"""
    return _localappdata() / "settings.json"


def default_data_home() -> Path:
    return _localappdata() if is_frozen() else app_home()


def data_home() -> Path:
    """可写目录：环境变量 > settings.json > 默认。"""
    env = os.environ.get(ENV_DATA_HOME)
    if env:
        return Path(env).expanduser()
    saved = _saved_data_dir()
    if saved and not looks_like_test_path(saved):
        return Path(saved).expanduser()
    return default_data_home()


def runs_root() -> Path:
    return data_home() / "runs"


def logs_root() -> Path:
    return data_home() / "logs"


def ensure_data_dirs() -> Path:
    home = data_home()
    for sub in ("runs", "logs"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    return home


# --------------------------------------------------------------------------- 设置读写


def _read_settings() -> dict:
    path = settings_file()
    try:
        # utf-8-sig：记事本 / PowerShell Set-Content 写出来的 JSON 常带 BOM，
        # 用 utf-8 严格解码会直接抛异常，用户会以为"设置没生效"。
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def apply_saved_settings() -> Path:
    """启动最早期调用：把 settings.json 里的 data_dir 灌进环境变量。

    防御：如果保存的路径带着 pytest / Temp 痕迹（跑测试时被写进真实配置的），
    直接丢弃并恢复默认——否则用户装好程序会看到一个 Temp 目录，且历史全是空的。
    """
    saved = _saved_data_dir()
    if saved and looks_like_test_path(saved):
        try:
            reset_data_dir()
        except OSError:
            pass
        os.environ.pop(ENV_DATA_HOME, None)
        return data_home()
    if saved and not os.environ.get(ENV_DATA_HOME):
        os.environ[ENV_DATA_HOME] = str(saved)
    return data_home()


def set_data_dir(path: str | Path) -> Path:
    """保存新的数据目录（立即写盘；生效需要重启，因为日志句柄已打开）。"""
    target = Path(path).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    (target / "runs").mkdir(exist_ok=True)
    (target / "logs").mkdir(exist_ok=True)

    settings = _read_settings()
    settings["data_dir"] = str(target)
    cfg = settings_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def reset_data_dir() -> Path:
    settings = _read_settings()
    settings.pop("data_dir", None)
    cfg = settings_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    os.environ.pop(ENV_DATA_HOME, None)
    return default_data_home()
