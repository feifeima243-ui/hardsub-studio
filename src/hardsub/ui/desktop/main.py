"""桌面客户端入口：``python -m hardsub.ui.desktop``。

两种运行方式：
- 独立运行（开发）：``python -m hardsub.ui.desktop --api http://127.0.0.1:8765``
- 由 ``launcher.py`` 拉起：launcher 负责起后端并把地址通过 ``--api`` 传进来。
"""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from pathlib import Path

from .main_window import MainWindow
from .style import app_qss, install_font
from .theme import apply_theme


APP_USER_MODEL_ID = "hardsub.studio.1.0"


def set_app_user_model_id() -> None:
    """任务栏图标的前提。

    Windows 用 AppUserModelID 把进程和"任务栏按钮"绑定；不设的话，
    从 Python 启动的窗口在任务栏上会显示成 python.exe 的图标。
    必须在 QApplication 创建**之前**调用。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:  # noqa: BLE001 - 老系统/受限环境忽略即可
        pass


def maybe_warn_ollama(window) -> None:
    """第一次启动时若本地没有 Ollama，给一次可跳转的提示（之后不再打扰）。

    只提示一次：在数据目录留一个标记文件，避免每次启动都弹。
    """
    from hardsub.runtime.appdirs import data_home

    marker = data_home() / ".ollama_hint_shown"
    if marker.exists():
        return

    def on_health(status: int, payload: dict | None) -> None:
        if status != 200 or not isinstance(payload, dict) or payload.get("ollama_ok"):
            return
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
        except OSError:
            pass
        from qfluentwidgets import MessageBox

        box = MessageBox(
            "需要本地 Ollama 服务",
            "翻译功能依赖本机的 Ollama（全部离线运行）。\n\n"
            "1. 打开 ollama.com/download 下载并安装\n"
            "2. 命令行执行：ollama pull qwen2.5:7b-instruct\n\n"
            "现在要打开下载页吗？",
            window,
        )
        box.yesButton.setText("打开下载页")
        box.cancelButton.setText("稍后")
        if box.exec():
            import webbrowser

            webbrowser.open("https://ollama.com/download")

    window.client.fetch("/health", on_health)


def _icon_path() -> Path | None:
    path = Path(__file__).resolve().parent / "assets" / "logo.png"
    return path if path.exists() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hardsub-gui")
    parser.add_argument("--api", default="http://127.0.0.1:8765", help="后端地址")
    parser.add_argument("--theme", default="auto", choices=["auto", "light", "dark"])
    parser.add_argument("--screenshot", default=None, help="渲染一帧到 PNG 后退出（CI/自检用）")
    parser.add_argument("--demo", action="store_true", help="填入一份演示状态（截图用）")
    parser.add_argument("--demo-kind", default="running", choices=["running", "ready"])
    parser.add_argument("--settings-tab", default=None, choices=["status", "general", "about"],
                        help="设置页二级导航（截图用）")
    parser.add_argument("--page", default="home", choices=["home", "history", "settings"],
                        help="截图前切到哪个页面")
    args = parser.parse_args(argv)

    # 高 DPI 在 Qt6 默认开启，这里只声明应用身份，避免任务栏图标错乱
    # 直接 `python -m hardsub.ui.desktop` 启动时（不经过 launcher）也要读到已保存的数据目录
    try:
        from hardsub.runtime.appdirs import apply_saved_settings

        apply_saved_settings()
    except Exception:  # noqa: BLE001
        pass

    set_app_user_model_id()   # 必须在 QApplication 之前

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv[:1])
    app.setApplicationName("hardsub-studio")
    app.setApplicationDisplayName("硬字幕工坊")

    icon = _icon_path()
    if icon is not None:
        app.setWindowIcon(QIcon(str(icon)))
    install_font(app)
    app.setStyleSheet(app_qss())
    apply_theme(args.theme)

    window = MainWindow(api_base=args.api)
    if args.page != "home":
        window.switch_to(args.page)   # 先定初始页，再 show，避免重排导致侧栏折叠
    if args.settings_tab:
        tab = {"status": 0, "general": 1, "about": 2}[args.settings_tab]
        window.settings_page.nav.setCurrentRow(tab)
    window.show()
    # 某些 DPI/尺寸组合下 FluentWindow 会在 show 时把侧边栏折回去，
    # 这里在 show 之后再强制展开一次（幂等，无动画避免闪）。
    window.navigationInterface.setExpandWidth(208)
    window.navigationInterface.expand(useAni=False)
    QTimer.singleShot(2500, lambda: maybe_warn_ollama(window))

    if args.demo:
        if args.demo_kind == "ready":
            window.home_page.simulate_ready()
        else:
            window.home_page.simulate_running()

    if args.screenshot:
        def _shot() -> None:
            window.grab().save(args.screenshot)
            app.quit()

        # 留出时间让 /history、/health 的异步请求回来再截图
        QTimer.singleShot(2200, _shot)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
