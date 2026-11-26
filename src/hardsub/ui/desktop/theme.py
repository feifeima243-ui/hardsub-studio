"""桌面客户端主题：跟随系统深浅色 + 品牌色。

qfluentwidgets 的 ``Theme.AUTO`` 已经会读注册表跟随系统；
这里额外做两件事：
1. 统一入口，避免各页面各自 ``setTheme`` 造成闪烁；
2. 提供一个"当前是否深色"的查询，供自绘组件（如拖拽区）取色。
"""

from __future__ import annotations

from qfluentwidgets import Theme, isDarkTheme, setTheme, setThemeColor

# 品牌色：深石墨。主按钮/进度条/选中态都取它 —— 参考 DeepSeek 桌面端的克制单色。
# 想换回蓝色只需改成 "#2B5CE6"（QSS 里的 #2B5CE6 强调色也一并改）。
BRAND_COLOR = "#24292F"


def apply_theme(mode: str = "auto") -> None:
    """mode: auto | light | dark"""
    mapping = {"auto": Theme.AUTO, "light": Theme.LIGHT, "dark": Theme.DARK}
    setTheme(mapping.get(mode, Theme.AUTO))
    setThemeColor(BRAND_COLOR)


def current_is_dark() -> bool:
    return bool(isDarkTheme())
