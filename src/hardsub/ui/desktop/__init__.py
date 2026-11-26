"""桌面客户端（PySide6 + qfluentwidgets）。"""

from __future__ import annotations

__all__ = ["MainWindow"]


def __getattr__(name: str):  # 延迟导入：没装 PySide6 时也能 import 包
    if name == "MainWindow":
        from .main_window import MainWindow

        return MainWindow
    raise AttributeError(name)
