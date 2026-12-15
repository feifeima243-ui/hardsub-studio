"""首页：拖拽 → 提交 → WebSocket 实时进度 → 结果。

线程安全约定：**所有 UI 更新都发生在主线程**。
`BackendClient` 的信号从 asyncio 线程发出，Qt 自动排队到主线程的槽函数，
本文件里没有一处直接跨线程调用 widget。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import (
    InfoBarPosition,
    BodyLabel,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    LargeTitleLabel,
    PrimaryPushButton,
    PushButton,
    SimpleCardWidget,
    Slider,
    SubtitleLabel,
)

from ..style import PAGE_MARGIN_H, PAGE_MARGIN_V, PAGE_SPACING
from ..widgets.drop_zone import DropZone
from ..widgets.log_view import LogView
from ..widgets.plate_preview import PlatePreview
from ..widgets.stage_progress import StageProgress
from ..widgets.typography import BodyText, HintText, PageTitle, SectionTitle


class HomePage(QWidget):
    def __init__(self, api_base: str, client, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api_base = api_base
        self.client = client
        self.video_path: str | None = None
        self.job_id: str | None = None
        self.run_dir: str | None = None
        self.setObjectName("homePage")

        # 页面放进滚动容器：面板可增删（比如底板样式）时不会把上面的控件挤重叠
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        inner = QWidget()
        inner.setObjectName("homeContent")
        scroll.setWidget(inner)
        outer.addWidget(scroll)

        root = QVBoxLayout(inner)
        root.setContentsMargins(PAGE_MARGIN_H, PAGE_MARGIN_V, PAGE_MARGIN_H, PAGE_MARGIN_V)
        root.setSpacing(PAGE_SPACING)

        root.addWidget(PageTitle("硬字幕工坊", self))
        root.addWidget(HintText("识别烧录字幕 → 擦除 → 翻译成英文 → 重新烧录，全程本地完成。", self))

        self.drop = DropZone(self)
        self.drop.setMinimumHeight(220)
        self.drop.setMaximumHeight(240)   # 固定高度：否则会挤掉下面的语言卡与日志
        root.addWidget(self.drop, 0)

        # 参数行：第一行放两个下拉框，第二行放说明（单行会被挤成两三行）
        options = SimpleCardWidget(self)
        opt_box = QVBoxLayout(options)
        opt_box.setContentsMargins(16, 10, 16, 10)
        opt_box.setSpacing(6)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(12)
        opt_row.addWidget(HintText("语言", options))
        self.lang = ComboBox(options)
        self.lang.addItem("简体中文 → English", userData=("zh", "en"))
        self.lang.addItem("English → 简体中文", userData=("en", "zh"))
        self.lang.setFixedWidth(190)
        opt_row.addWidget(self.lang)

        opt_row.addSpacing(16)
        opt_row.addWidget(HintText("翻译引擎", options))
        self.engine_box = ComboBox(options)
        self.engine_box.addItem("本地 Ollama", userData="ollama")
        self.engine_box.addItem("云端 API", userData="openai")
        self.engine_box.setFixedWidth(130)
        opt_row.addWidget(self.engine_box)

        self.model_box = ComboBox(options)
        self.model_box.setFixedWidth(190)
        self.model_box.setVisible(False)
        opt_row.addWidget(self.model_box)
        opt_row.addStretch(1)
        opt_box.addLayout(opt_row)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(12)
        mode_row.addWidget(HintText("字幕处理模式", options))
        self.mode_box = ComboBox(options)
        self.mode_box.addItem("AI 擦除背景（最干净）", userData="inpaint")
        self.mode_box.addItem("半透明底板遮盖（快）", userData="semi_transparent")
        self.mode_box.addItem("保留中文，英文加在下方", userData="new_bottom")
        self.mode_box.setFixedWidth(230)
        mode_row.addWidget(self.mode_box)
        mode_row.addStretch(1)
        opt_box.addLayout(mode_row)
        opt_box.addWidget(
            HintText("inpaint：LaMa 擦除后重烧（最慢但背景无痕）；"
                     "semi_transparent / new_bottom：跳过擦除，约快 3 倍", options)
        )
        root.addWidget(options)

        # 底板样式面板：仅 semi_transparent 模式显示
        from PySide6.QtWidgets import QPushButton

        self.plate_card = SimpleCardWidget(self)
        plate_box = QVBoxLayout(self.plate_card)
        plate_box.setContentsMargins(16, 10, 16, 10)
        plate_box.setSpacing(8)

        color_row = QHBoxLayout()
        color_row.setSpacing(8)
        color_row.addWidget(HintText("底板颜色", self.plate_card))
        self._plate_color = "#000000"
        self._swatches: dict[str, QPushButton] = {}
        for hex_value, label in (
            ("#000000", "黑"),
            ("#FFFFFF", "白"),
            ("#3A3A3A", "深灰"),
            ("#C8C8C8", "浅灰"),
        ):
            btn = QPushButton(label, self.plate_card)
            btn.setFixedSize(48, 30)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=hex_value: self._pick_plate_color(c))
            self._swatches[hex_value] = btn
            color_row.addWidget(btn)
        color_row.addStretch(1)

        alpha_row = QHBoxLayout()
        alpha_row.setSpacing(10)
        alpha_row.addWidget(HintText("不透明度", self.plate_card))
        self.plate_slider = Slider(Qt.Orientation.Horizontal, self.plate_card)
        self.plate_slider.setRange(0, 255)
        self.plate_slider.setValue(225)
        self.plate_slider.setFixedWidth(220)
        self.plate_alpha_label = HintText("225", self.plate_card)
        self.plate_alpha_label.setFixedWidth(36)
        alpha_row.addWidget(self.plate_slider)
        alpha_row.addWidget(self.plate_alpha_label)
        alpha_row.addStretch(1)

        self.plate_preview = PlatePreview(self.plate_card)
        plate_box.addLayout(color_row)
        plate_box.addLayout(alpha_row)
        plate_box.addWidget(self.plate_preview)
        self.plate_card.setVisible(False)
        root.addWidget(self.plate_card)

        self.plate_slider.valueChanged.connect(self._on_plate_alpha)
        self.mode_box.currentIndexChanged.connect(self._on_mode_changed)
        self._pick_plate_color("#000000")

        self.progress = StageProgress(self)
        root.addWidget(self.progress)

        log_card = SimpleCardWidget(self)
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(12, 10, 12, 10)
        log_layout.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(SectionTitle("处理日志", log_card), 1)
        self.conn_label = HintText("未连接", log_card)
        head.addWidget(self.conn_label, 0)
        log_layout.addLayout(head)
        self.log = LogView(log_card)
        self.log.setMinimumHeight(140)
        log_layout.addWidget(self.log, 1)
        root.addWidget(log_card, 2)

        # 底部动作区
        actions = QHBoxLayout()
        self.open_video = PushButton(FIF.PLAY, "打开成片", self)
        self.open_video.setEnabled(False)
        self.open_folder = PushButton(FIF.FOLDER, "打开目录", self)
        self.open_folder.setEnabled(False)
        actions.addWidget(self.open_video)
        actions.addWidget(self.open_folder)
        actions.addStretch(1)
        self.cancel_button = PushButton(FIF.CANCEL, "取消", self)
        self.cancel_button.setEnabled(False)
        self.start_button = PrimaryPushButton(FIF.PLAY, "开始处理", self)
        self.start_button.setObjectName("primaryAction")
        self.start_button.setEnabled(False)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.start_button)
        root.addLayout(actions)

        # ---- 绑定
        self.drop.fileSelected.connect(self._on_file)
        self.drop.rejected.connect(self._on_rejected)
        self.start_button.clicked.connect(self._start)
        self.cancel_button.clicked.connect(self._cancel)
        self.open_video.clicked.connect(self._open_video)
        self.open_folder.clicked.connect(self._open_folder)

        if client is not None:
            client.event.connect(self._on_event)
            client.submitted.connect(self._on_submitted)
            client.failed.connect(self._on_failed)
            client.connection.connect(self._on_connection)

    # ------------------------------------------------------------------ 文件

    def _on_file(self, path: str) -> None:
        self.video_path = path
        self.start_button.setEnabled(self.job_id is None)
        self.log.append(f"已选择：{path}")

    def _on_rejected(self, reason: str) -> None:
        InfoBar.warning("无法使用该文件", reason, duration=4000, parent=self.window())
        self.log.append(f"[告警] {reason}", level="warn")

    # ------------------------------------------------------------------ 任务

    def _start(self) -> None:
        if not self.video_path or self.client is None:
            return
        # 新任务开始：撤掉上一轮遗留的翻译告警，并重置"本次是否降级"
        self._clear_translate_banner()
        self._job_degraded = False
        self.log.clear()
        self.progress.reset()
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.open_video.setEnabled(False)
        self.open_folder.setEnabled(False)
        mode = self.mode_box.currentData() or "inpaint"
        src_lang, tgt_lang = self.lang.currentData() or ("zh", "en")
        overrides = [
            f"burnin.mode={mode}",
            f"translate.source_lang={src_lang}",
            f"translate.target_lang={tgt_lang}",
        ]
        if mode == "semi_transparent":
            overrides += [
                f"burnin.plate_color={self._plate_color}",
                f"burnin.plate_alpha={self.plate_slider.value()}",
            ]
        detail = f"底板 {self._plate_color} / {self.plate_slider.value()}" if mode == "semi_transparent" else ""
        self.log.append(
            f"提交任务：{Path(self.video_path).name}（{src_lang}→{tgt_lang}，模式 {mode} {detail}）"
        )
        engine = self.engine_box.currentData() or "ollama"
        model = self.model_box.currentData() or ""
        self.client.submit(
            self.video_path,
            overrides=overrides,
            translate_engine=engine,
            ollama_model=(model or None) if engine == "ollama" else None,
        )

    def _cancel(self) -> None:
        if self.job_id and self.client is not None:
            self.client.cancel(self.job_id)
            self.log.append("[告警] 已请求取消…", level="warn")
            self.cancel_button.setEnabled(False)

    def _on_submitted(self, dto: dict) -> None:
        self.job_id = dto.get("job_id")
        self.run_dir = dto.get("run_dir")
        self.log.append(f"任务已入队：{self.job_id}（{dto.get('state')}）")
        if dto.get("state") == "queued":
            self.progress.stage_label.setText("排队中…")

    def _on_failed(self, message: str) -> None:
        self.log.append(f"[错误] {message}", level="error")
        InfoBar.error("出错了", message, duration=6000, parent=self.window())
        self.start_button.setEnabled(bool(self.video_path))
        self.cancel_button.setEnabled(False)

    # ------------------------------------------------------------------ WebSocket

    def _on_connection(self, ok: bool) -> None:
        self._connected = bool(ok)
        self._render_conn_label()

    def _render_conn_label(self) -> None:
        if not getattr(self, "_connected", False):
            self.conn_label.setText("未连接（重试中）")
            self.conn_label.setStyleSheet("color: #D9822B;")
        elif getattr(self, "_snapshot_error", ""):
            self.conn_label.setText("已连接（状态降级）")
            self.conn_label.setStyleSheet("color: #D9822B;")
        else:
            self.conn_label.setText("已连接")
            self.conn_label.setStyleSheet("color: #2FA84F;")

    def _apply_snapshot_error(self, error: str) -> None:
        """快照构造失败：连接还在，但状态未知——要显式告诉用户，不能静默。"""
        previous = getattr(self, "_snapshot_error", "")
        self._snapshot_error = error
        self._render_conn_label()
        if previous == error:
            return
        self.log.append(f"[告警] 后端状态快照构造失败：{error}", level="warn")
        bar = getattr(self, "_snapshot_bar", None)
        if bar is not None:
            try:
                bar.close()
            except RuntimeError:
                pass
        self._snapshot_bar = InfoBar.warning(
            "连接正常，但状态同步降级",
            f"后端未能生成任务列表快照：{error}\n"
            "已连接并继续接收实时进度；任务列表可能为空，可稍后重试刷新。",
            duration=-1,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self.window(),
        )

    def _clear_snapshot_error(self) -> None:
        if not getattr(self, "_snapshot_error", ""):
            return
        self._snapshot_error = ""
        bar = getattr(self, "_snapshot_bar", None)
        if bar is not None:
            try:
                bar.close()
            except RuntimeError:
                pass
        self._snapshot_bar = None
        self._render_conn_label()

    def _on_event(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "snapshot":
            error = msg.get("error")
            if isinstance(error, str) and error.strip():
                self._apply_snapshot_error(error.strip())
            else:
                self._clear_snapshot_error()
            return
        if kind == "log":
            if msg.get("job_id") == self.job_id:
                raw_line = msg.get("line")
                line = raw_line if isinstance(raw_line, str) else str(raw_line if raw_line is not None else "")
                self.log.append(line)
                self._maybe_warn_translate(line)
            return
        if msg.get("job_id") not in (self.job_id, None):
            return

        if kind in ("stage", "progress"):
            self.progress.update_progress(
                msg.get("global_pct", 0.0),
                msg.get("stage"),
                msg.get("title"),
                msg.get("stage_pct"),
            )
        elif kind == "job":
            state = msg.get("state")
            if state in ("done", "failed", "cancelled"):
                ok = state == "done"
                self.job_id = None
                run_dir = msg.get("run_dir")
                if isinstance(run_dir, str) and run_dir:
                    self.run_dir = run_dir
                self.progress.finish(ok)
                self.cancel_button.setEnabled(False)
                self.start_button.setEnabled(bool(self.video_path))
                self.open_video.setEnabled(ok)
                self.open_folder.setEnabled(bool(self.run_dir))
                self.log.append(
                    f"任务结束：{state}（耗时 {msg.get('elapsed_s')}s）",
                    level="ok" if ok else "error",
                )
                if ok and not getattr(self, "_job_degraded", False):
                    # 本次翻译没降级 → 之前的告警已过期，立刻撤掉
                    self._clear_translate_banner()
                if ok:
                    final = self._final_path()
                    if final is not None:
                        self.log.append(f"最终成片: {final}", level="ok")
                    self.log.append(f"输出目录: {Path(self.run_dir or '').joinpath('output')}")
                    run_id = Path(self.run_dir).name if self.run_dir else ""
                    if run_id and self.client is not None:
                        self.client.fetch(f"/runs/{run_id}/stats", self._on_usage)
                if ok:
                    InfoBar.success("处理完成", "成片已生成，可点击「打开成片」查看。", duration=5000, parent=self.window())
                elif state == "failed":
                    InfoBar.error("处理失败", msg.get("error") or "请查看日志", duration=6000, parent=self.window())
            elif state == "running":
                self.progress.stage_label.setText("已启动…")

    # ------------------------------------------------------------------ 结果

    def _final_path(self) -> Path | None:
        if not self.run_dir:
            return None
        run = Path(self.run_dir)
        for rel in ("output/final.mp4", "stages/s110_burnin/output/final.mp4"):
            candidate = run / rel
            if candidate.is_file():
                return candidate
        return None

    def _open_video(self) -> None:
        target = self._final_path()
        if target is None:
            InfoBar.error(
                "找不到成片",
                f"在 {self.run_dir} 下没有 output/final.mp4。\n请检查「设置 → 存储位置」是否指向了预期目录。",
                duration=8000,
                parent=self.window(),
            )
            self.log.append("[错误] 找不到成片，请检查输出目录设置", level="error")
            return
        self._startfile(target, "成片")

    def _open_folder(self) -> None:
        if not self.run_dir:
            InfoBar.warning("还没有任务", "先处理一个视频吧。", parent=self.window())
            return
        run = Path(self.run_dir)
        target = run / "output" if (run / "output").is_dir() else run
        self._startfile(target, "目录")

    def _startfile(self, target: Path, what: str) -> None:
        """os.startfile 失败必须让用户看见，不能静默。"""
        try:
            os.startfile(str(target))  # noqa: S606
        except OSError as exc:
            InfoBar.error(
                f"打不开{what}",
                f"{target}\n{exc}",
                duration=8000,
                parent=self.window(),
            )

    def _on_usage(self, status: int, payload: dict | None) -> None:
        """任务结束后展示本次 Token 消耗与预估成本。"""
        if status == 409:
            detail = payload.get("detail") if isinstance(payload, dict) else ""
            self.log.append(
                f"[告警] 该任务产物已损坏，无法读取翻译统计：{detail or status}",
                level="warn",
            )
            return
        if status != 200 or not isinstance(payload, dict):
            return
        usage = payload.get("usage") or {}
        cost = payload.get("cost") or {}
        total = usage.get("total_tokens") or 0
        if not total:
            return
        line = (
            f"本次 Tokens: 输入 {usage.get('prompt_tokens', 0)} / "
            f"输出 {usage.get('completion_tokens', 0)}（共 {total}）"
        )
        if cost.get("known"):
            line += f"，预估 ${cost.get('usd', 0):.4f} ≈ ¥{cost.get('cny', 0):.4f}（{cost.get('model')}）"
        else:
            line += f"；{cost.get('model') or '本地模型'} 不计费"
        self.log.append(line, level="ok")

    # ------------------------------------------------------------------ 翻译引擎

    def load_translate_config(self) -> None:
        if self.client is not None:
            self.client.fetch("/config/translate", self._on_translate_cfg)

    def _on_translate_cfg(self, status: int, payload: dict | None) -> None:
        if status != 200 or not isinstance(payload, dict):
            return
        engine = payload.get("engine") or "ollama"
        self._preferred_model = payload.get("ollama_model") if isinstance(payload.get("ollama_model"), str) else ""
        index = self.engine_box.findData(engine)
        if index >= 0:
            self.engine_box.setCurrentIndex(index)
        self._on_engine_changed()

    def _on_engine_changed(self, _index: int = 0) -> None:
        engine = self.engine_box.currentData()
        self.model_box.setVisible(engine == "ollama")
        if engine == "ollama":
            self._load_models()

    def _load_models(self) -> None:
        """本地模型列表来自后端的 /ollama/models（读 ollama list）。"""
        if self.client is None:
            return
        self.client.fetch("/ollama/models", self._on_models)

    def _on_models(self, status: int, payload: dict | None) -> None:
        self.model_box.clear()
        preferred = getattr(self, "_preferred_model", "")
        if status != 200 or not isinstance(payload, dict):
            self.model_box.addItem("（读取失败）", userData="")
            return
        models = payload.get("models")
        models = [m for m in models if isinstance(m, str)] if isinstance(models, list) else []
        if not models:
            self.model_box.addItem("（没有可用模型）", userData="")
            self.model_box.setToolTip(
                "Ollama 在运行但读不到模型：到「设置 → 系统状态」点「重启本地 Ollama（带模型目录）」"
            )
            return
        for name in models:
            self.model_box.addItem(name, userData=name)
        if preferred:
            pos = self.model_box.findData(preferred)
            if pos >= 0:
                self.model_box.setCurrentIndex(pos)
        self.model_box.setToolTip("")

    # ------------------------------------------------------------------ 翻译告警

    def _clear_translate_banner(self) -> None:
        bar = getattr(self, "_translate_bar", None)
        if bar is not None:
            try:
                bar.close()
            except RuntimeError:
                pass
        self._translate_bar = None

    def _maybe_warn_translate(self, line: str) -> None:
        """翻译降级为 passthrough 时，界面必须给出醒目的持久警告。"""
        if "翻译服务异常" not in line and "本次翻译未成功" not in line:
            return
        self._job_degraded = True
        if getattr(self, "_translate_bar", None) is not None:
            return
        self._translate_bar = InfoBar.warning(
            "翻译服务异常 · 当前为未翻译直出模式",
            "Ollama 不可用或模型未加载，成片会保留原文字幕。\n"
            "请到「设置 → 系统状态」确认模型是否就绪；若显示「已连接但读不到模型」，"
            "点「重启本地 Ollama」即可。\n"
            "若暂时不想折腾本地模型，也可以在「设置 → 通用设置 → 翻译服务配置」"
            "切换为云端 API 引擎（填好 Base / Key / 模型即可）。",
            duration=-1,          # 不自动消失，但要能被"环境恢复"或"新任务"清掉
            position=InfoBarPosition.TOP_RIGHT,
            parent=self.window(),
        )

    def clear_translate_banner(self) -> None:
        """外部（例如设置页发现模型恢复）调用，撤掉过期告警。"""
        self._clear_translate_banner()

    # ------------------------------------------------------------------ 底板样式

    def _on_mode_changed(self, _index: int) -> None:
        self.plate_card.setVisible(self.mode_box.currentData() == "semi_transparent")

    def _pick_plate_color(self, color: str) -> None:
        self._plate_color = color
        for hex_value, btn in self._swatches.items():
            border = "2px solid #24292F" if hex_value == color else "1px solid rgba(120,120,120,0.6)"
            btn.setStyleSheet(
                f"QPushButton {{ background: {hex_value}; color: "
                f"{'#FFFFFF' if hex_value in ('#000000', '#3A3A3A') else '#1A1A1A'};"
                f" border: {border}; border-radius: 6px; font-size: 12px; }}"
            )
        self._refresh_preview()

    def _on_plate_alpha(self, value: int) -> None:
        self.plate_alpha_label.setText(str(value))
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        self.plate_preview.set_style(self._plate_color, self.plate_slider.value())

    # ------------------------------------------------------------------ 演示

    def simulate_ready(self) -> None:
        """截图用：已选文件、尚未开始（主按钮为可点击的深色态）。"""
        self.drop.title.setText("2.mp4")
        self.drop.hint.setText("12.8 MB · 拖入新文件可替换")
        self.drop._set_state("selected")
        self.video_path = r"D:\videos\2.mp4"
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.open_video.setEnabled(False)
        self.open_folder.setEnabled(False)
        self._on_connection(True)
        self.log.append("已选择：D:\\videos\\2.mp4")

    def simulate_running(self) -> None:
        """截图/演示用：塞入一份"正在擦除"的典型状态。"""
        self.drop.title.setText("2.mp4")
        self.drop.hint.setText("12.8 MB · 拖入新文件可替换")
        self.drop._set_state("selected")
        self.video_path = r"D:\videos\2.mp4"
        self.job_id = "demo01"
        self.run_dir = r"D:\dulizhanziliao\deepseek\hardsub-studio\runs\m3_a"
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.open_video.setEnabled(True)
        self.open_folder.setEnabled(True)
        self._on_connection(True)
        for line in (
            "提交任务：2.mp4",
            "任务已入队：demo01（running）",
            "[s20_detect] 执行: 候选区域检测（3fps 粗扫）",
            "det 调用 26/96 帧（复用其余帧）",
            "轨迹: 3 条（字幕 1 / 标题 2）；时间窗 1 段",
            "[告警] 检测到 2 条大字标题轨迹（标题不翻译、不烧录）",
            "[s30_ocr] 执行: 变更驱动 OCR（候选窗内加密）",
            "OCR 调用 60/385 帧（16%），单帧中位 168.5ms，得到 68 行",
            "[s70_translate] 翻译 19/19 条（批次 9 条，4.9s）",
            "[s90_inpaint] 执行: 擦除硬字幕",
            "LaMa provider: ['CUDAExecutionProvider', 'CPUExecutionProvider']",
            "PROGRESS: 500/962",
        ):
            self.log.append(line)
        self.progress.update_progress(0.62, "s90_inpaint", "擦除硬字幕", 0.52)
