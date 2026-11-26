"""日志窗：只读、自动滚动、按级别着色、限制总行数。

为什么用 QPlainTextEdit 而不是 QTextEdit：前者为"大量只追加文本"优化，
2000 行滚动不卡；后者会做富文本布局，行数一多就掉帧。
"""

from __future__ import annotations

import re

from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QWidget, QVBoxLayout
from qfluentwidgets import PlainTextEdit

MAX_LINES = 2000

# 命中顺序很重要：先判错误，再判告警
_LEVELS = [
    ("error", re.compile(r"\b(ERROR|错误|失败|Traceback|Exception)\b|错误:")),
    ("warn", re.compile(r"告警|警告|WARN|warn")),
    ("ok", re.compile(r"完成|done|PASS|✓")),
]

_COLORS = {
    "error": QColor("#E5484D"),
    "warn": QColor("#D9822B"),
    "ok": QColor("#2FA84F"),
    "info": None,
}


def classify(line: str) -> str:
    for level, pattern in _LEVELS:
        if pattern.search(line):
            return level
    return "info"


class LogView(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.text = PlainTextEdit(self)
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(MAX_LINES)
        self.text.setPlaceholderText("处理日志会显示在这里…")
        layout.addWidget(self.text)

        self._formats = {}
        for level, color in _COLORS.items():
            fmt = QTextCharFormat()
            if color is not None:
                fmt.setForeground(color)
            self._formats[level] = fmt

    def append(self, line: str, level: str | None = None) -> None:
        if not line:
            return
        level = level or classify(line)
        cursor = self.text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(line + "\n", self._formats.get(level, self._formats["info"]))
        self.text.setTextCursor(cursor)
        self.text.ensureCursorVisible()

    def clear(self) -> None:
        self.text.clear()

    def plain_text(self) -> str:  # 测试用
        return self.text.toPlainText()
