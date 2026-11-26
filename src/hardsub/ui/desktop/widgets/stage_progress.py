"""进度区：全局进度条 + 当前阶段文字 + 13 个阶段刻度。

分段刻度只做"到哪一段了"的指示，不追求像素级精确——
真正的百分比来自服务端的加权计算（P1.3 的 WEIGHTS）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, ProgressBar, SubtitleLabel

STAGE_LABELS = [
    ("s00_probe", "探测"),
    ("s10_extract", "抽帧"),
    ("s20_detect", "检测"),
    ("s30_ocr", "识别"),
    ("s40_segment", "分段"),
    ("s50_asr", "语音"),
    ("s60_align", "对齐"),
    ("s70_translate", "翻译"),
    ("s80_mask", "掩膜"),
    ("s90_inpaint", "擦除"),
    ("s100_mux", "合流"),
    ("s110_burnin", "烧录"),
    ("s120_qc", "质检"),
]


class StageProgress(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        head = QHBoxLayout()
        self.stage_label = SubtitleLabel("准备就绪", self)
        self.percent_label = BodyLabel("", self)
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        head.addWidget(self.stage_label, 1)
        head.addWidget(self.percent_label, 0)
        layout.addLayout(head)

        self.bar = ProgressBar(self)
        self.bar.setValue(0)
        layout.addWidget(self.bar)

        self.dots = QHBoxLayout()
        self.dots.setSpacing(4)
        self._dot_labels: list[BodyLabel] = []
        for _, label in STAGE_LABELS:
            dot = BodyLabel(label, self)
            dot.setStyleSheet("color: palette(mid); font-size: 11px;")
            self.dots.addWidget(dot)
            self._dot_labels.append(dot)
        self.dots.addStretch(1)
        layout.addLayout(self.dots)

        self._stage_ids = [sid for sid, _ in STAGE_LABELS]

    # ------------------------------------------------------------------ 更新

    def reset(self) -> None:
        self.bar.setValue(0)
        self.stage_label.setText("准备就绪")
        self.percent_label.setText("")
        for dot in self._dot_labels:
            dot.setStyleSheet("color: palette(mid); font-size: 11px;")

    def update_progress(self, global_pct: float, stage: str | None, stage_title: str | None, stage_pct: float | None) -> None:
        pct = max(0.0, min(1.0, float(global_pct or 0.0)))
        self.bar.setValue(int(round(pct * 100)))
        self.percent_label.setText(f"{pct * 100:.0f}%")

        if stage:
            title = stage_title or next((lbl for sid, lbl in STAGE_LABELS if sid == stage), stage)
            if stage_pct is not None:
                self.stage_label.setText(f"正在{title} · {stage_pct * 100:.0f}%")
            else:
                self.stage_label.setText(f"正在{title}")
            self._mark_dots(stage)

    def finish(self, ok: bool) -> None:
        self.bar.setValue(100 if ok else self.bar.value())
        self.stage_label.setText("已完成" if ok else "已停止")
        self.percent_label.setText("100%" if ok else self.percent_label.text())

    def _mark_dots(self, current: str) -> None:
        if current not in self._stage_ids:
            return
        idx = self._stage_ids.index(current)
        for i, dot in enumerate(self._dot_labels):
            if i < idx:
                dot.setStyleSheet("color: #2FA84F; font-size: 11px;")
            elif i == idx:
                dot.setStyleSheet("color: #24292F; font-size: 11px; font-weight: 600;")
            else:
                dot.setStyleSheet("color: palette(mid); font-size: 11px;")
