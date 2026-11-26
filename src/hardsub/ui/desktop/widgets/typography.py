"""排版组件：统一的标题/正文层级。

用法：
    PageTitle("历史记录")      # 24px 加粗
    SectionTitle("处理日志")    # 16px 中粗
    BodyText("……")             # 13px 常规
"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel, QWidget

from ..style import FONT_FAMILY, SIZE_BODY, SIZE_PAGE_TITLE, SIZE_SECTION, SIZE_SMALL


class _Base(QLabel):
    size = SIZE_BODY
    weight = QFont.Weight.Normal

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        font = QFont(FONT_FAMILY)
        font.setPixelSize(self.size)
        font.setWeight(self.weight)
        self.setFont(font)
        self.setWordWrap(True)


class PageTitle(_Base):
    size = SIZE_PAGE_TITLE
    weight = QFont.Weight.DemiBold


class SectionTitle(_Base):
    size = SIZE_SECTION
    weight = QFont.Weight.DemiBold


class BodyText(_Base):
    size = SIZE_BODY
    weight = QFont.Weight.Normal


class HintText(_Base):
    size = SIZE_SMALL
    weight = QFont.Weight.Normal

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setStyleSheet("color: rgba(128,128,128,0.95);")
