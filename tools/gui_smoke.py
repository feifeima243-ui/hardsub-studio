"""GUI 端到端冒烟：真后端 + 真任务 + 真 WS，offscreen 渲染。

用法：
    python -m uvicorn hardsub.server.app:create_app --factory --port 8765 &
    python tools/gui_smoke.py http://127.0.0.1:8765


不做人工点击：用 QTimer 在事件循环里模拟"选文件 → 开始"，跑到 25s 截图退出。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from hardsub.ui.desktop.main_window import MainWindow  # noqa: E402
from hardsub.ui.desktop.theme import apply_theme  # noqa: E402

VIDEO = os.environ.get("HSR_SMOKE_VIDEO", r"C:\Users\17928\Desktop\tiktok\Jewelry Video\2.mp4")
SHOT = os.environ.get("HSR_SMOKE_SHOT", ".scratch/gui_smoke.png")
API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"

state: dict[str, object] = {}


def main() -> int:
    app = QApplication(sys.argv[:1])
    apply_theme("auto")
    win = MainWindow(api_base=API)
    win.show()

    page = win.home_page

    def pick() -> None:
        from pathlib import Path

        page.drop.select(Path(VIDEO))
        page._start()
        state["started"] = True

    def snapshot() -> None:
        state["bar"] = page.progress.bar.value()
        state["stage"] = page.progress.stage_label.text()
        state["log_tail"] = page.log.plain_text().splitlines()[-3:]
        state["conn"] = page.conn_label.text()
        win.grab().save(SHOT)
        print("conn   :", state["conn"])
        print("stage  :", state["stage"])
        print("bar    :", state["bar"])
        print("log尾部:")
        for line in state["log_tail"]:
            print("   ", line[:110])
        app.quit()

    QTimer.singleShot(1200, pick)
    QTimer.singleShot(25000, snapshot)
    app.exec()

    ok = (state.get("bar") or 0) > 0 and state.get("conn") == "已连接" and "正在" in str(state.get("stage"))
    print("VERDICT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
