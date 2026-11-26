"""半透明底板预览控件：所见即所得地画出"颜色 + 不透明度"的效果。

为了让人一眼看出"透明度"，背景画成棋盘格（和 PS 一样），
再在上面叠一块圆角矩形与示例文字。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget


class PlatePreview(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor("#000000")
        self._alpha = 225
        self.setMinimumSize(280, 96)

    def set_style(self, color: str, alpha: int) -> None:
        self._color = QColor(color)
        self._alpha = max(0, min(255, int(alpha)))
        self.update()

    # ------------------------------------------------------------------ 绘制

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)

        # 棋盘格底：显示"透明"参照
        cell = 10
        painter.fillRect(rect, QColor(255, 255, 255))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(226, 226, 226))
        for y in range(rect.top(), rect.bottom(), cell):
            for x in range(rect.left(), rect.right(), cell):
                if ((x - rect.left()) // cell + (y - rect.top()) // cell) % 2 == 0:
                    painter.drawRect(QRectF(x, y, cell, cell))

        # 底板
        plate = QRectF(rect).adjusted(18, 24, -18, -24)
        fill = QColor(self._color)
        fill.setAlpha(self._alpha)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor(0, 0, 0, 40), 1))
        painter.drawRoundedRect(plate, 10, 10)

        # 示例文字
        lum = 0.299 * self._color.red() + 0.587 * self._color.green() + 0.114 * self._color.blue()
        painter.setPen(QColor(255, 255, 255) if lum < 140 else QColor(20, 20, 20))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(18)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(
            plate,
            int(Qt.AlignmentFlag.AlignCenter),
            "Sample Text · 示例字幕",
        )
        painter.end()
