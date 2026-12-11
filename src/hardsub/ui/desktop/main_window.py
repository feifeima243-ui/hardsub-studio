"""主窗口骨架：Fluent 侧边栏 + QStackedWidget 内容区。"""

from __future__ import annotations

from PySide6.QtCore import QSize, QTimer
from PySide6.QtWidgets import QApplication
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    NavigationItemPosition,
    NavigationPushButton,
    setThemeColor,
)

from .api_client import BackendClient
from .pages.history_page import HistoryPage
from .pages.home_page import HomePage
from .pages.settings_page import SettingsPage
from .theme import BRAND_COLOR


class MainWindow(FluentWindow):
    def __init__(self, api_base: str = "http://127.0.0.1:8765") -> None:
        super().__init__()
        self.api_base = api_base.rstrip("/")
        self.client = BackendClient(self.api_base)

        self.home_page = HomePage(self.api_base, self.client, self)
        self.history_page = HistoryPage(self.api_base, self, self.client)
        self.settings_page = SettingsPage(self.api_base, self, self.client)

        self._init_navigation()
        self._init_window()
        # 首页下拉框初始化（异步，不阻塞启动）
        QTimer.singleShot(0, self.sync_translate_config)
        self.client.start()

    # ------------------------------------------------------------------ 构建

    def _init_navigation(self) -> None:
        self.addSubInterface(self.home_page, FIF.HOME, "首页")
        self.addSubInterface(self.history_page, FIF.HISTORY, "历史记录")
        self.addSubInterface(
            self.settings_page, FIF.SETTING, "设置", position=NavigationItemPosition.BOTTOM
        )

        self.navigationInterface.addSeparator()
        # 必须是 NavigationPushButton：普通 PushButton 放进 NavigationInterface
        # 不会被它的点击路由接管（表现为"按钮在、点了没反应"）。
        self.open_runs_button = NavigationPushButton(FIF.FOLDER, "运行目录", False, self)
        self.navigationInterface.addWidget(
            routeKey="openRuns",
            widget=self.open_runs_button,
            position=NavigationItemPosition.BOTTOM,
            onClick=self._open_runs_dir,
        )

    def _init_window(self) -> None:
        from pathlib import Path

        from PySide6.QtGui import QIcon

        icon = Path(__file__).resolve().parent / "assets" / "logo.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.setWindowTitle("硬字幕工坊 · hardsub-studio")
        self.resize(1180, 780)
        self.setMinimumSize(QSize(980, 640))

        self.setMicaEffectEnabled(True)
        setThemeColor(BRAND_COLOR)

        self.navigationInterface.setExpandWidth(208)
        self.navigationInterface.setMinimumExpandWidth(1000)
        self.navigationInterface.setCollapsible(False)   # 禁止折叠：字体放大后布局重算会把它挤回图标态
        self.navigationInterface.expand(useAni=False)

    # ------------------------------------------------------------------ 导航

    def sync_translate_config(self) -> None:
        """启动时把已保存的翻译引擎/模型同步到首页下拉框。"""
        self.home_page.load_translate_config()

    def clear_translate_banner(self) -> None:
        """把"环境已恢复"的通知转给首页，撤掉过期的翻译告警。"""
        self.home_page.clear_translate_banner()

    def switch_to(self, key: str) -> None:
        """key: home | history | settings"""
        mapping = {
            "home": self.home_page,
            "history": self.history_page,
            "settings": self.settings_page,
        }
        target = mapping.get(key)
        if target is not None:
            self.switchTo(target)

    # ------------------------------------------------------------------ 生命周期

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self.client.stop()
        finally:
            super().closeEvent(event)

    # ------------------------------------------------------------------ 动作

    def _open_runs_dir(self) -> None:
        import subprocess

        from ..runtime.appdirs import ensure_data_dirs, runs_root

        ensure_data_dirs()
        subprocess.Popen(["explorer", str(runs_root())])