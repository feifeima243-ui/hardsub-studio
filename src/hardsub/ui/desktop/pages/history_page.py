"""历史记录页：/history 列表 + 双击操作菜单（P2.3）。"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ..style import PAGE_MARGIN_H, PAGE_MARGIN_V, PAGE_SPACING
from ..widgets.typography import HintText, PageTitle
from qfluentwidgets import (
    Action,
    FluentIcon as FIF,
    InfoBar,
    PushButton,
    RoundMenu,
    TableWidget,
)

STATUS_TEXT = {"done": "成功", "failed": "失败", "incomplete": "未完成", "running": "进行中"}
STATUS_COLOR = {
    "done": QColor("#2FA84F"),
    "failed": QColor("#E5484D"),
    "incomplete": QColor("#D9822B"),
    "running": QColor("#2B5CE6"),
}


def _usage_text(run: dict) -> str:
    """Tokens / 成本：本地模型显示"免费"，云端显示人民币估算。"""
    total = run.get("usage_total_tokens")
    if isinstance(total, bool) or not isinstance(total, (int, float)) or total <= 0:
        return "-"
    if run.get("cost_known"):
        cny = run.get("cost_cny")
        cny = float(cny) if isinstance(cny, (int, float)) and not isinstance(cny, bool) else 0.0
        return f"{int(total):,} · ¥{cny:.4f}"
    return f"{int(total):,} · 免费"


def _short_time(value: object) -> str:
    if not isinstance(value, str) or not value:
        return "-"
    text = value.replace("T", " ")
    return text[5:16] if len(text) >= 16 else text


class HistoryPage(QWidget):
    def __init__(self, api_base: str, parent: QWidget | None = None, client=None) -> None:
        super().__init__(parent)
        self.api_base = api_base
        self.client = client
        self._runs: list[dict] = []
        self.setObjectName("historyPage")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN_H, PAGE_MARGIN_V, PAGE_MARGIN_H, PAGE_MARGIN_V)
        layout.setSpacing(PAGE_SPACING)

        head = QHBoxLayout()
        head.addWidget(PageTitle("历史记录", self), 1)
        self.edit_button = PushButton(FIF.EDIT, "编辑字幕", self)
        self.edit_button.setEnabled(False)
        head.addWidget(self.edit_button, 0)
        self.refresh_button = PushButton(FIF.SYNC, "刷新", self)
        head.addWidget(self.refresh_button, 0)
        layout.addLayout(head)

        self.hint = HintText("双击一行可以打开成片、质检报告或所在目录。", self)
        layout.addWidget(self.hint)

        self.table = TableWidget(self)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            ["时间", "视频", "状态", "耗时", "CER", "漏擦率", "Tokens / 成本"]
        )
        self.table.verticalHeader().hide()
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        # 最后一列不要被拉伸挤压，否则表头 "Tokens / 成本" 会被裁掉；
        # 让"视频"列吃剩余宽度。
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setColumnWidth(0, 130)
        self.table.setColumnWidth(1, 260)
        self.table.setColumnWidth(2, 90)
        self.table.setColumnWidth(3, 90)
        self.table.setColumnWidth(4, 90)
        self.table.setColumnWidth(5, 90)
        self.table.setColumnWidth(6, 150)   # "4,932 · ¥0.0023" 需要更宽
        self.table.verticalHeader().setDefaultSectionSize(42)   # 行高拉开，别挤在一起
        header_font = self.table.horizontalHeader().font()
        header_font.setBold(True)
        header_font.setPixelSize(13)
        self.table.horizontalHeader().setFont(header_font)
        layout.addWidget(self.table, 1)

        self.refresh_button.clicked.connect(self.refresh)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.edit_button.clicked.connect(self._edit_selected)
        if self.client is not None:
            self.client.failed.connect(lambda msg: InfoBar.error("读取历史失败", msg, parent=self.window()))

    # ------------------------------------------------------------------ 加载

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._runs:
            self.refresh()

    def refresh(self) -> None:
        if self.client is None:
            return
        self.client.fetch("/history?limit=200", self._on_history)

    def _on_history(self, status: int, payload: dict | None) -> None:
        if status != 200 or not isinstance(payload, dict):
            detail = payload.get("detail") if isinstance(payload, dict) else None
            self.hint.setText(f"读取失败：{detail}" if detail else f"读取失败（HTTP {status}）")
            return
        raw_runs = payload.get("runs")
        # 后端异常时可能给出非列表：过滤掉坏元素，保证表格不出错
        self._runs = [r for r in raw_runs if isinstance(r, dict)] if isinstance(raw_runs, list) else []
        self._fill()
        root = payload.get("runs_root") if isinstance(payload.get("runs_root"), str) else ""
        self.hint.setText(
            f"共 {len(self._runs)} 条记录 · 数据目录: {root} · 双击一行可打开成片/报告/目录。"
        )

    def _fill(self) -> None:
        self.table.setRowCount(len(self._runs))
        for row, run in enumerate(self._runs):
            qc = run.get("qc") if isinstance(run.get("qc"), dict) else {}
            status = str(run.get("status") or "incomplete")
            elapsed = run.get("elapsed_s")
            cer = qc.get("cer")
            residual = qc.get("residual_rate")

            cells = [
                _short_time(run.get("created_at")),
                run.get("input_name") or "-",
                STATUS_TEXT.get(status, status),
                f"{elapsed:.0f}s" if isinstance(elapsed, (int, float)) else "-",
                f"{cer * 100:.1f}%" if isinstance(cer, (int, float)) else "-",
                f"{residual * 100:.0f}%" if isinstance(residual, (int, float)) else "-",
                _usage_text(run),
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(str(text))
                if col == 2 and run.get("degraded"):
                    item.setToolTip(str(run.get("degraded_reason") or "该任务数据损坏，已降级显示"))
                if col == 2:
                    item.setForeground(STATUS_COLOR.get(status, QColor("gray")))
                elif col == 6:
                    item.setForeground(QColor("#5B6B7B") if run.get("usage_total_tokens") else QColor("gray"))
                elif col == 4 and isinstance(cer, (int, float)):
                    item.setForeground(QColor("#2FA84F") if qc.get("passed") else QColor("#D9822B"))
                self.table.setItem(row, col, item)

    # ------------------------------------------------------------------ 交互

    def _run_at(self, row: int) -> dict | None:
        if 0 <= row < len(self._runs):
            return self._runs[row]
        return None

    def _artifact(self, run: dict, key: str) -> Path | None:
        rank = run.get("run_dir")
        rel = (run.get("artifacts") or {}).get(key)
        if not rank or not rel:
            return None
        path = Path(rank) / rel
        return path if path.exists() else None

    def _on_selection(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        self.edit_button.setEnabled(len(rows) == 1)

    def _edit_selected(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        if len(rows) != 1:
            return
        self._open_editor(self._run_at(rows.pop()))

    def _open_editor(self, run: dict | None) -> None:
        if not run or self.client is None:
            return
        from ..dialogs.subtitle_editor import SubtitleEditorDialog

        dialog = SubtitleEditorDialog(self.api_base, self.client, str(run.get("run_id")), self.window())
        dialog.exec()
        # 重烧是异步任务，稍后刷新列表能看到新状态
        self.refresh()

    def _on_double_click(self, row: int, _col: int) -> None:
        run = self._run_at(row)
        if run is None:
            return
        status = run.get("status")
        final = self._artifact(run, "output_video") or self._artifact(run, "final_video")
        report = self._artifact(run, "qc_html")
        run_dir = Path(run.get("run_dir") or "")

        menu = RoundMenu(parent=self)
        act_folder = Action(FIF.FOLDER, "打开所在目录")
        act_play = Action(FIF.PLAY, "播放最终成片")
        act_report = Action(FIF.DOCUMENT, "打开质检报告")
        act_edit = Action(FIF.EDIT, "编辑字幕并重新烧录…")
        act_edit.setEnabled(run.get("run_id") is not None)

        # 未完成/失败的任务没有可用成片，只允许看目录与日志
        act_play.setEnabled(bool(final) and status == "done")
        act_report.setEnabled(report is not None)
        act_folder.setEnabled(bool(run.get("run_dir")) and run_dir.exists())

        act_folder.triggered.connect(lambda: self._open(run_dir))
        act_play.triggered.connect(lambda: self._open(final))
        act_report.triggered.connect(lambda: self._open(report))
        act_edit.triggered.connect(lambda: self._open_editor(run))

        menu.addAction(act_folder)
        menu.addAction(act_play)
        menu.addAction(act_report)
        menu.addAction(act_edit)
        menu.exec(QCursor.pos())

    def _open(self, target: Path | None) -> None:
        if target is None:
            return
        try:
            os.startfile(str(target))  # noqa: S606 - Windows 用默认程序打开
        except OSError as exc:
            InfoBar.error("打开失败", f"{target}\n{exc}", parent=self.window())
