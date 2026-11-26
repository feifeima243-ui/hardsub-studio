"""全局视觉规范：字体、字号层级、卡片与表格的细节。

为什么集中在这里：字体一旦散落在各页面里，中英文混排就会出现
"这里粗一点、那里细一点"的廉价感。统一到一处，改一次全局生效。
"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

# 中文用微软雅黑 UI，英文回退 Segoe UI —— 两者字形风格接近，混排不打架
FONT_FAMILY = "Microsoft YaHei UI"
FONT_FALLBACKS = ("Segoe UI", "Noto Sans CJK SC", "Microsoft YaHei")

# 字号层级（px）
SIZE_PAGE_TITLE = 24
SIZE_SECTION = 16
SIZE_BODY = 13
SIZE_SMALL = 12

# 页面外边距：留出呼吸感
PAGE_MARGIN_H = 40
PAGE_MARGIN_V = 26
PAGE_SPACING = 14


def install_font(app: QApplication) -> None:
    font = QFont(FONT_FAMILY, 10)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    app.setFont(font)


def app_qss() -> str:
    """全局 QSS：只改通用观感，不动 Fluent 控件自身的绘制。"""
    return """
    QToolTip {
        border-radius: 6px;
        padding: 6px 8px;
    }
    /* 表格：表头加粗、行更高、选中行有明确底色 */
    QHeaderView::section {
        font-weight: 600;
        padding: 10px 8px;
        border: none;
    }
    QTableWidget::item {
        padding: 8px 8px;
    }
    QTableWidget::item:selected {
        background: rgba(36, 41, 47, 0.10);
    }
    /* 主操作按钮：深色填充 + 8px 圆角，接近 DeepSeek 桌面端的克制配色 */
    #primaryAction {
        background-color: #1F2328;
        color: #FFFFFF;
        border: none;
        border-radius: 8px;
        padding: 8px 18px;
        font-weight: 600;
    }
    #primaryAction:hover {
        background-color: #2C3238;
    }
    #primaryAction:disabled {
        background-color: rgba(120, 120, 120, 0.25);
        color: rgba(255, 255, 255, 0.75);
    }
    QListView#settingsNav {
        border: none;
        background: transparent;
        outline: none;
    }
    QListView#settingsNav::item {
        padding: 10px 14px;
        border-radius: 8px;
        margin: 2px 4px;
        color: palette(text);
    }
    QListView#settingsNav::item:selected {
        background: rgba(36, 41, 47, 0.10);
        color: #24292F;
        font-weight: 600;
    }
    """


def card_qss() -> str:
    """卡片：极细边框 + 轻背景，与主背景区分开。"""
    return """
    QFrame#fluentCard, QWidget#fluentCard {
        border: 1px solid rgba(120, 120, 120, 0.18);
        border-radius: 10px;
        background: rgba(120, 120, 120, 0.04);
    }
    """
