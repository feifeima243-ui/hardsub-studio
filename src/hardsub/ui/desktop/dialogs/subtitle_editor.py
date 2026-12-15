"""字幕编辑器：左播放器 + 右字幕表格，点行自动 seek 到该句。

轻量版替代完整 Subtitle Edit：
- 只做「时间轴三列 + 译文」编辑，够用且不臃肿；
- 保存走 `POST /runs/{id}/reburn`：写回 segments_tgt.json 后只重跑 S110/S120；
- 播放器用 QMediaPlayer（Windows 走 WMF）；HEVC 等无解码器时给出提示而不是卡死。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ..widgets.typography import HintText
from qfluentwidgets import (
    BodyLabel,
    FluentIcon as FIF,
    InfoBar,
    PrimaryPushButton,
    PushButton,
    Slider,
    TableWidget,
)


class SubtitleEditorDialog(QDialog):
    def __init__(self, api_base: str, client, run_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api_base = api_base
        self.client = client
        self.run_id = run_id
        self._rows: list[str] = []
        self._starts: list[float] = []
        self._media_ready = False

        self.setWindowTitle(f"编辑字幕 · {run_id}")
        self.resize(1180, 720)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        self.hint = BodyLabel("加载中…", self)
        self.hint.setStyleSheet("color: rgba(128,128,128,0.95);")
        root.addWidget(self.hint)

        body = QHBoxLayout()
        body.setSpacing(14)

        # ---------------- 左：播放器
        left = QVBoxLayout()
        left.setSpacing(8)
        self.video = QVideoWidget(self)
        self.video.setMinimumSize(520, 300)
        self.video.setStyleSheet("background: #000;")
        left.addWidget(self.video, 1)

        controls = QHBoxLayout()
        self.play_button = PushButton(FIF.PLAY, "播放", self)
        self.time_label = BodyLabel("00:00.0 / 00:00.0", self)
        controls.addWidget(self.play_button, 0)
        controls.addWidget(self.time_label, 1)
        left.addLayout(controls)

        self.position = Slider(Qt.Orientation.Horizontal, self)
        self.position.setRange(0, 1000)
        left.addWidget(self.position)
        body.addLayout(left, 1)

        # ---------------- 右：字幕表格
        right = QVBoxLayout()
        right.setSpacing(6)

        tools = QHBoxLayout()
        tools.setSpacing(6)
        tools.addWidget(HintText("选中行后：", self))
        self.merge_button = PushButton(FIF.LAYOUT, "合并", self)
        self.split_button = PushButton(FIF.CUT, "在播放处拆分", self)
        self.insert_button = PushButton(FIF.ADD, "插入行", self)
        self.delete_button = PushButton(FIF.DELETE, "删除", self)
        for btn in (self.merge_button, self.split_button, self.insert_button, self.delete_button):
            tools.addWidget(btn)
        tools.addStretch(1)
        right.addLayout(tools)
        right.addWidget(HintText("开始时间 / 结束时间（秒） · 译文", self))
        self.table = TableWidget(self)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["开始", "结束", "译文"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        right.addWidget(self.table, 1)
        body.addLayout(right, 1)

        root.addLayout(body, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = PushButton("关闭", self)
        self.save_button = PrimaryPushButton(FIF.SAVE, "保存并重新烧录", self)
        self.save_button.setEnabled(False)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)
        root.addLayout(buttons)

        # ---------------- 播放器
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.6)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.errorOccurred.connect(self._on_player_error)

        self.play_button.clicked.connect(self._toggle_play)
        self.position.sliderMoved.connect(lambda v: self.player.setPosition(int(v * self.player.duration() / 1000)))
        self.table.cellClicked.connect(self._seek_to_row)
        self.merge_button.clicked.connect(self._merge_rows)
        self.split_button.clicked.connect(self._split_row)
        self.insert_button.clicked.connect(self._insert_row)
        self.delete_button.clicked.connect(self._delete_rows)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button.clicked.connect(self._save)

        self.client.fetch(f"/runs/{run_id}/subtitles", self._on_loaded)

    # ------------------------------------------------------------------ 数据

    def _on_loaded(self, status: int, payload: dict | None) -> None:
        if status != 200 or not isinstance(payload, dict):
            detail = payload.get("detail") if isinstance(payload, dict) else None
            prefix = "该任务产物已损坏，无法读取" if status == 409 else "读取失败"
            text = f"{prefix}：{detail}" if detail else f"{prefix}（HTTP {status}）"
            self.hint.setText(text)
            InfoBar.error("无法读取字幕", text, duration=8000, parent=self)
            return

        segments = payload.get("segments") or []
        self.table.setRowCount(len(segments))
        self._rows, self._starts = [], []
        for row, seg in enumerate(segments):
            self._rows.append(str(seg.get("segment_id")))
            self._starts.append(float(seg.get("start") or 0))
            for col, value in enumerate((seg.get("start"), seg.get("end"))):
                item = QTableWidgetItem(f"{float(value or 0):.2f}")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)
            self.table.setItem(row, 2, QTableWidgetItem(str(seg.get("text") or "")))

        video = payload.get("video_path") or ""
        if video and Path(video).is_file():
            self.player.setSource(QUrl.fromLocalFile(video))
            self._media_ready = True
            self.hint.setText(f"共 {len(segments)} 条 · 点一行会跳到该句开始处播放")
        else:
            self.hint.setText(f"共 {len(segments)} 条 · 未找到可播放的视频（预览不可用，但仍可编辑并重烧）")
        self.save_button.setEnabled(bool(segments))

    # ------------------------------------------------------------------ 播放器

    def _toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.play_button.setText("播放")
        else:
            self.player.play()
            self.play_button.setText("暂停")

    def _seek_to_row(self, row: int, _col: int) -> None:
        if not self._media_ready or row >= len(self._starts):
            return
        start = self._starts[row]
        self.player.setPosition(int(start * 1000))
        self.player.play()
        self.play_button.setText("暂停")

    def _on_position(self, pos: int) -> None:
        dur = max(1, self.player.duration())
        self.position.setValue(int(pos * 1000 / dur))
        self.time_label.setText(f"{_fmt(pos)} / {_fmt(self.player.duration())}")

    def _on_duration(self, duration: int) -> None:
        self.time_label.setText(f"{_fmt(self.player.position())} / {_fmt(duration)}")

    def _on_player_error(self, *_args) -> None:
        self.hint.setText("视频无法解码（可能需要 HEVC 解码器）——编辑与重烧不受影响")

    # ------------------------------------------------------------------ 行操作

    def _selected(self) -> list[int]:
        return sorted({i.row() for i in self.table.selectedItems()})

    def _next_id(self) -> str:
        biggest = 0
        for sid in self._rows:
            digits = "".join(ch for ch in sid if ch.isdigit())
            biggest = max(biggest, int(digits) if digits else 0)
        return f"s{biggest + 1:04d}"

    def _row_times(self, row: int) -> tuple[float, float]:
        def _val(col: int, fallback: float) -> float:
            item = self.table.item(row, col)
            try:
                return float(item.text()) if item else fallback
            except (ValueError, AttributeError):
                return fallback

        return _val(0, 0.0), _val(1, 0.0)

    def _row_text(self, row: int) -> str:
        item = self.table.item(row, 2)
        return item.text() if item else ""

    def _set_row(self, row: int, start: float, end: float, text: str) -> None:
        self.table.setItem(row, 0, QTableWidgetItem(f"{start:.2f}"))
        self.table.setItem(row, 1, QTableWidgetItem(f"{end:.2f}"))
        self.table.setItem(row, 2, QTableWidgetItem(text))

    def _merge_rows(self) -> None:
        rows = self._selected()
        if len(rows) < 2:
            InfoBar.warning("至少要选两行", "按住 Shift/Ctrl 选相邻几行再合并。", parent=self)
            return
        starts = [self._row_times(r)[0] for r in rows]
        ends = [self._row_times(r)[1] for r in rows]
        text = " ".join(t for t in (self._row_text(r).strip() for r in rows) if t)
        first = rows[0]
        self._set_row(first, min(starts), max(ends), text)

        for row in reversed(rows[1:]):
            self.table.removeRow(row)
            del self._rows[row]
        self.table.clearSelection()
        self.table.selectRow(first)
        self.hint.setText(f"已合并 {len(rows)} 行")

    def _split_row(self) -> None:
        rows = self._selected()
        if len(rows) != 1:
            InfoBar.warning("请只选一行", "拆分需要选中单独一行。", parent=self)
            return
        row = rows[0]
        start, end = self._row_times(row)
        position = self.player.position() / 1000 if self._media_ready else (start + end) / 2
        if not (start < position < end):
            position = (start + end) / 2
            self.hint.setText("播放进度不在该行区间内，已按中点拆分")

        text = self._row_text(row)
        head, tail = _split_text(text)
        self._set_row(row, start, position, head)

        insert_at = row + 1
        self.table.insertRow(insert_at)
        self._rows.insert(insert_at, self._next_id())
        self._set_row(insert_at, position, end, tail)
        self.table.clearSelection()
        self.table.selectRow(insert_at)

    def _insert_row(self) -> None:
        rows = self._selected()
        at = (rows[0] + 1) if rows else self.table.rowCount()
        prev_end = self._row_times(at - 1)[1] if at > 0 else 0.0
        start = prev_end + 0.05
        self.table.insertRow(at)
        self._rows.insert(at, self._next_id())
        self._set_row(at, start, start + 1.5, "")
        self.table.clearSelection()
        self.table.selectRow(at)
        self.table.editItem(self.table.item(at, 2))

    def _delete_rows(self) -> None:
        rows = self._selected()
        if not rows:
            return
        for row in reversed(rows):
            self.table.removeRow(row)
            del self._rows[row]
        self.hint.setText(f"已删除 {len(rows)} 行")

    # ------------------------------------------------------------------ 保存

    def _collect(self) -> list[dict] | None:
        segments: list[dict] = []
        for row in range(self.table.rowCount()):
            try:
                start = float((self.table.item(row, 0) or QTableWidgetItem("0")).text())
                end = float((self.table.item(row, 1) or QTableWidgetItem("0")).text())
            except ValueError:
                InfoBar.error("时间格式不对", f"第 {row + 1} 行必须是数字（秒）", parent=self)
                return None
            if end <= start:
                InfoBar.error("时间区间无效", f"第 {row + 1} 行：结束必须大于开始", parent=self)
                return None
            text = (self.table.item(row, 2).text() if self.table.item(row, 2) else "").strip()
            segments.append({"segment_id": self._rows[row], "start": start, "end": end, "text": text})
        return segments

    def _save(self) -> None:
        segments = self._collect()
        if segments is None:
            return
        self.save_button.setEnabled(False)
        self.hint.setText("正在提交重新烧录…")
        self.client.post_json(
            f"/runs/{self.run_id}/reburn",
            {"segments": segments, "replace_all": True},
            self._on_saved,
        )

    def _on_saved(self, status: int, payload: dict | None) -> None:
        self.save_button.setEnabled(True)
        if status in (200, 202) and isinstance(payload, dict):
            InfoBar.success("已提交重新烧录", "完成后在历史记录里打开新成片。", duration=5000, parent=self)
            self.accept()
            return
        detail = (payload or {}).get("detail") if isinstance(payload, dict) else f"HTTP {status}"
        prefix = "该任务产物已损坏，无法重烧" if status == 409 else "提交失败"
        text = f"{prefix}：{detail}"
        self.hint.setText(text)
        InfoBar.error("无法重烧", text, duration=8000, parent=self)

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self.player.stop()
        finally:
            super().closeEvent(event)


def _split_text(text: str) -> tuple[str, str]:
    """按最接近中点的空格拆成两半；没有空格就把原文放前半、后半留空。"""
    text = (text or "").strip()
    if not text:
        return "", ""
    words = text.split()
    if len(words) < 2:
        return text, ""
    best, best_diff = 1, 10**9
    for i in range(1, len(words)):
        head = " ".join(words[:i])
        diff = abs(len(head) - len(text) / 2)
        if diff < best_diff:
            best, best_diff = i, diff
    return " ".join(words[:best]), " ".join(words[best:])


def _fmt(ms: int) -> str:
    seconds = max(0, ms) / 1000
    return f"{int(seconds // 60):02d}:{seconds % 60:04.1f}"
