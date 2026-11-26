"""拖拽区：接受视频文件，非法格式就地提示。

视觉反馈用动态属性 ``state`` + QSS 控制，避免在拖拽事件里反复切 stylesheet
（切 stylesheet 会触发整棵样式树重算，拖拽时明显卡顿）。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import QFrame, QVBoxLayout
from qfluentwidgets import (
    BodyLabel,
    FluentIcon as FIF,
    LargeTitleLabel,
    PushButton,
    TransparentToolButton,
)

VIDEO_SUFFIXES = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".webm", ".m4v", ".ts"}


class DropZone(QFrame):
    fileSelected = Signal(str)   # 合法视频
    rejected = Signal(str)       # 非法文件（带原因）

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setProperty("state", "idle")
        self.setAcceptDrops(True)
        self.setMinimumHeight(240)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.icon = TransparentToolButton(FIF.ADD_TO, self)
        self.icon.setFixedSize(56, 56)
        self.title = LargeTitleLabel("把视频拖到这里", self)
        _f = self.title.font()
        _f.setPixelSize(20)
        _f.setWeight(_f.Weight.DemiBold)
        self.title.setFont(_f)
        self.hint = BodyLabel("支持 mp4 / mkv / mov / avi / webm", self)
        self.pick_button = PushButton(FIF.FOLDER, "选择视频文件…", self)
        self.pick_button.clicked.connect(self.browse)

        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.title, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.hint, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(6)
        layout.addWidget(self.pick_button, 0, Qt.AlignmentFlag.AlignHCenter)

        self._apply_style()

    # ------------------------------------------------------------------ 拖拽

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        urls = event.mimeData().urls()
        if urls and urls[0].isLocalFile():
            self._set_state("hover")
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self._set_state("idle")
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._set_state("idle")
        urls = event.mimeData().urls()
        if not urls:
            return
        path = Path(urls[0].toLocalFile())
        self.select(path)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.browse()

    # ------------------------------------------------------------------ 选择

    def browse(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频", "", "视频文件 (*.mp4 *.mkv *.mov *.avi *.flv *.webm *.m4v *.ts)"
        )
        if path:
            self.select(Path(path))

    def select(self, path: Path) -> None:
        if not path.is_file():
            self.rejected.emit(f"文件不存在：{path}")
            return
        if path.suffix.lower() not in VIDEO_SUFFIXES:
            self.rejected.emit(f"不支持的文件类型 {path.suffix or '(无扩展名)'}，请选择视频文件")
            return
        self._show_file(path)
        self.fileSelected.emit(str(path))

    def _show_file(self, path: Path) -> None:
        size_mb = path.stat().st_size / 1e6
        self.title.setText(path.name)
        self.hint.setText(f"{size_mb:.1f} MB · 拖入新文件可替换")
        self._set_state("selected")

    def reset(self) -> None:
        self.title.setText("把视频拖到这里")
        self.hint.setText("支持 mp4 / mkv / mov / avi / webm")
        self._set_state("idle")

    # ------------------------------------------------------------------ 样式

    def _set_state(self, state: str) -> None:
        if self.property("state") == state:
            return
        self.setProperty("state", state)
        self._apply_style()

    def _apply_style(self) -> None:
        # 用 QSS + 动态属性：拖拽时只重算一次，不闪
        self.setStyleSheet(
            """
            #dropZone {
                border: 2px dashed rgba(120,120,120,0.55);
                border-radius: 12px;
                background: transparent;
            }
            #dropZone[state="hover"] {
                border: 2px dashed #24292F;
                background: rgba(36,41,47,0.06);
            }
            #dropZone[state="selected"] {
                border: 2px solid rgba(36,41,47,0.55);
                background: rgba(36,41,47,0.04);
            }
            """
        )
        self.style().unpolish(self)
        self.style().polish(self)
