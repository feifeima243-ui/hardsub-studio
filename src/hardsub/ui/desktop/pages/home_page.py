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
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    LargeTitleLabel,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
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
from ....backends.downloader.yt_dlp import validate_url


class HomePage(QWidget):
    def __init__(self, api_base: str, client, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.api_base = api_base
        self.client = client
        self.video_path: str | None = None
        self.job_id: str | None = None
        self.run_dir: str | None = None
        # 下载状态（与处理任务完全独立）
        self._dl_active_id: str | None = None
        self._pending_download_path: str | None = None
        self._filling_from_download = False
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

        # ---- 视频链接下载（独立于处理任务）----
        self.dl_card = SimpleCardWidget(self)
        dl_box = QVBoxLayout(self.dl_card)
        dl_box.setContentsMargins(16, 10, 16, 10)
        dl_box.setSpacing(6)
        dl_box.addWidget(SectionTitle("粘贴链接下载", self.dl_card))

        dl_row = QHBoxLayout()
        dl_row.setSpacing(10)
        self.dl_url = LineEdit(self.dl_card)
        self.dl_url.setPlaceholderText("粘贴视频链接（http/https；不支持 DRM 与播放列表）")
        self.dl_url.textChanged.connect(self._refresh_dl_buttons)
        dl_row.addWidget(self.dl_url, 1)
        self.dl_download_button = PrimaryPushButton(FIF.DOWNLOAD, "下载", self.dl_card)
        self.dl_download_button.setEnabled(False)
        self.dl_download_button.clicked.connect(self._start_download)
        dl_row.addWidget(self.dl_download_button)
        self.dl_cancel_button = PushButton(FIF.CANCEL, "取消下载", self.dl_card)
        self.dl_cancel_button.setEnabled(False)
        self.dl_cancel_button.clicked.connect(self._cancel_download)
        dl_row.addWidget(self.dl_cancel_button)
        dl_box.addLayout(dl_row)

        self.dl_progress = ProgressBar(self.dl_card)
        self.dl_progress.setRange(0, 100)
        self.dl_progress.setValue(0)
        dl_box.addWidget(self.dl_progress)
        self.dl_status = HintText("", self.dl_card)
        dl_box.addWidget(self.dl_status)

        self.dl_advanced_toggle = CheckBox("高级选项（使用浏览器 Cookie）", self.dl_card)
        self.dl_advanced_toggle.toggled.connect(self._on_dl_advanced_toggled)
        dl_box.addWidget(self.dl_advanced_toggle)
        self.dl_advanced = QWidget(self.dl_card)
        adv_box = QVBoxLayout(self.dl_advanced)
        adv_box.setContentsMargins(0, 0, 0, 0)
        adv_box.setSpacing(4)
        adv_row = QHBoxLayout()
        adv_row.setSpacing(10)
        adv_row.addWidget(HintText("浏览器", self.dl_advanced))
        self.dl_cookie = ComboBox(self.dl_advanced)
        self.dl_cookie.addItem("不使用浏览器 Cookie", userData="")
        self.dl_cookie.addItem("Chrome", userData="chrome")
        self.dl_cookie.addItem("Edge", userData="edge")
        self.dl_cookie.addItem("Firefox", userData="firefox")
        self.dl_cookie.setFixedWidth(200)
        adv_row.addWidget(self.dl_cookie)
        adv_row.addStretch(1)
        adv_box.addLayout(adv_row)
        self.dl_cookie_warning = HintText(
            "⚠ 读取浏览器 Cookie 可能涉及登录态，请仅在下载自己有权访问的内容时使用。",
            self.dl_advanced,
        )
        self.dl_cookie_warning.setStyleSheet("color: #E5484D;")
        adv_box.addWidget(self.dl_cookie_warning)
        self.dl_advanced.setVisible(False)
        dl_box.addWidget(self.dl_advanced)
        root.addWidget(self.dl_card, 0)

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
        if not getattr(self, "_filling_from_download", False):
            # 用户手动选择了文件：丢弃尚未填入的下载结果，避免任务结束后被覆盖
            self._pending_download_path = None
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
        self._refresh_dl_buttons()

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
            self._restore_downloads_from_snapshot(msg)
            return
        if kind in ("download_job", "download_progress", "download_done", "download_error"):
            self._on_download_event(msg)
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
                self._flush_pending_download()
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

    # ------------------------------------------------------------------ 链接下载

    def _refresh_dl_buttons(self, *_args) -> None:
        has_url = bool(self.dl_url.text().strip())
        self.dl_download_button.setEnabled(has_url and self._dl_active_id is None)

    def _on_dl_advanced_toggled(self, checked: bool) -> None:
        self.dl_advanced.setVisible(bool(checked))

    def _selected_cookie_mode(self) -> str | None:
        """只有展开高级选项并选择浏览器时才返回；默认永远不读 Cookie。"""
        if not self.dl_advanced_toggle.isChecked():
            return None
        data = self.dl_cookie.currentData()
        return data if data in ("chrome", "edge", "firefox") else None

    def _download_request_body(self) -> dict | None:
        raw = self.dl_url.text().strip()
        if not raw:
            self._set_dl_status("请输入视频链接", error=True)
            return None
        try:
            clean = validate_url(raw)
        except Exception as exc:  # noqa: BLE001 - 校验错误直接展示中文
            self._set_dl_status(f"链接不合法：{exc}", error=True)
            return None
        body: dict = {"url": clean}
        cookie = self._selected_cookie_mode()
        if cookie in ("chrome", "edge", "firefox"):
            body["cookie_mode"] = cookie
        return body

    def _set_dl_status(self, text: str, *, error: bool = False, ok: bool = False) -> None:
        self.dl_status.setText(text)
        if error:
            self.dl_status.setStyleSheet("color: #E5484D;")
        elif ok:
            self.dl_status.setStyleSheet("color: #2FA84F;")
        else:
            self.dl_status.setStyleSheet("")

    def _start_download(self) -> None:
        if self._dl_active_id is not None or self.client is None:
            return
        body = self._download_request_body()
        if body is None:
            return
        self.dl_download_button.setEnabled(False)
        self.dl_cancel_button.setEnabled(False)
        self.dl_progress.setValue(0)
        self._set_dl_status("正在提交下载任务…")
        self.client.post_json("/download", body, self._on_download_submitted)

    def _on_download_submitted(self, status: int, payload: dict | None) -> None:
        if status in (200, 202) and isinstance(payload, dict) and isinstance(payload.get("download_id"), str):
            dl_id = payload["download_id"]
            if self._dl_active_id is None:
                self._adopt_download(dl_id)
            self.dl_cancel_button.setEnabled(True)
            self._handle_download_job(payload)
            return
        detail = payload.get("detail") if isinstance(payload, dict) and isinstance(payload.get("detail"), str) else ""
        if status == 400:
            text = detail or "链接不合法"
            self._set_dl_status(f"无法下载：{text}", error=True)
            InfoBar.error("无法下载", text, duration=6000, parent=self.window())
        else:
            text = detail or f"HTTP {status}"
            self._set_dl_status(f"提交下载失败：{text}", error=True)
            InfoBar.error("提交下载失败", text, duration=6000, parent=self.window())
        self.dl_cancel_button.setEnabled(False)
        self._refresh_dl_buttons()

    def _adopt_download(self, download_id: str) -> None:
        self._dl_active_id = download_id
        self.dl_download_button.setEnabled(False)
        self.dl_cancel_button.setEnabled(True)

    def _handle_download_job(self, payload: dict) -> None:
        state = payload.get("state")
        if state == "queued":
            pos = payload.get("queue_position")
            if isinstance(pos, int) and pos > 0:
                self._set_dl_status(f"已排队（前面还有 {pos} 个任务）")
            else:
                self._set_dl_status("已排队（即将开始）")
        elif state == "running":
            self.dl_cancel_button.setEnabled(True)
            pct = payload.get("percent")
            if isinstance(pct, (int, float)):
                self.dl_progress.setValue(int(round(max(0.0, min(1.0, float(pct))) * 100)))
            self._set_dl_status("下载中…")
        elif state == "cancelled":
            self._dl_active_id = None
            self.dl_cancel_button.setEnabled(False)
            self.dl_progress.setValue(0)
            self._set_dl_status("已取消（链接已保留，可重试）")
            self._refresh_dl_buttons()

    def _handle_download_progress(self, payload: dict) -> None:
        pct = payload.get("percent")
        value = max(0.0, min(1.0, float(pct))) if isinstance(pct, (int, float)) else 0.0
        self.dl_progress.setValue(int(round(value * 100)))
        parts = [f"下载中 {int(round(value * 100))}%"]
        speed = payload.get("speed")
        if isinstance(speed, (int, float)) and speed > 0:
            parts.append(f"{speed / 1_048_576:.1f} MB/s")
        eta = payload.get("eta")
        if isinstance(eta, (int, float)) and eta >= 0:
            parts.append(f"剩余 {int(eta)} 秒")
        self._set_dl_status(" · ".join(parts))

    def _handle_download_done(self, payload: dict) -> None:
        self._dl_active_id = None
        self.dl_cancel_button.setEnabled(False)
        self.dl_progress.setValue(100)
        path = payload.get("downloaded_path")
        filename = payload.get("filename") or (Path(path).name if isinstance(path, str) else "视频")
        if not isinstance(path, str) or not path:
            self._set_dl_status("下载完成但未返回文件路径", error=True)
            self._refresh_dl_buttons()
            return
        target = Path(path)
        if not target.is_file():
            self._set_dl_status(f"下载完成但文件不存在：{target}", error=True)
            InfoBar.error("文件不存在", f"下载的文件不存在：{target}", duration=6000, parent=self.window())
            self._refresh_dl_buttons()
            return
        self._refresh_dl_buttons()
        if self.job_id is not None:
            # 处理任务进行中：不替换当前输入文件，等任务结束后再填入
            self._pending_download_path = str(target)
            self._set_dl_status(f"下载完成：{filename}（当前有处理任务，结束后自动填入拖拽区）")
            return
        self._apply_downloaded_file(target)

    def _handle_download_error(self, payload: dict) -> None:
        self._dl_active_id = None
        self.dl_cancel_button.setEnabled(False)
        error = payload.get("error")
        text = error if isinstance(error, str) and error else "下载失败"
        self._set_dl_status(f"下载失败：{text}", error=True)
        InfoBar.error("下载失败", text, duration=8000, parent=self.window())
        self._refresh_dl_buttons()

    def _apply_downloaded_file(self, target: Path) -> None:
        """把下载结果填入拖拽区（与手动选择一致，不自动开始处理）。"""
        self._pending_download_path = None
        self._filling_from_download = True
        try:
            self.drop.select(target)
        finally:
            self._filling_from_download = False
        if self.video_path == str(target):
            self._set_dl_status(
                f"下载完成：{target.name} 已填入拖拽区（确认后点「开始处理」）", ok=True
            )
        else:
            self._set_dl_status(f"下载的文件不是支持的视频格式：{target.name}", error=True)

    def _flush_pending_download(self) -> None:
        path = self._pending_download_path
        if not path:
            return
        target = Path(path)
        if target.is_file():
            self._apply_downloaded_file(target)
        else:
            self._pending_download_path = None
            self._set_dl_status(f"下载的文件已不存在：{target}", error=True)

    def _cancel_download(self) -> None:
        if self._dl_active_id is None or self.client is None:
            return
        dl_id = self._dl_active_id
        self.dl_cancel_button.setEnabled(False)
        self._set_dl_status("正在取消下载…")
        self.client.post_json(f"/downloads/{dl_id}/cancel", {}, self._on_download_cancel_response)

    def _on_download_cancel_response(self, status: int, payload: dict | None) -> None:
        detail = payload.get("detail") if isinstance(payload, dict) and isinstance(payload.get("detail"), str) else ""
        if status == 409:
            self._set_dl_status("下载已结束，无需取消")
            self.dl_cancel_button.setEnabled(False)
        elif status in (200, 202) and isinstance(payload, dict):
            if payload.get("state") == "cancelled" and payload.get("download_id") == self._dl_active_id:
                self._handle_download_job(payload)
        else:
            self._set_dl_status(f"取消下载失败：{detail or f'HTTP {status}'}", error=True)
            self.dl_cancel_button.setEnabled(self._dl_active_id is not None)

    def _on_download_event(self, msg: dict) -> bool:
        kind = msg.get("type")
        dl_id = msg.get("download_id")
        if kind not in ("download_job", "download_progress", "download_done", "download_error"):
            return False
        if not isinstance(dl_id, str):
            return True
        if self._dl_active_id is None and kind in ("download_job", "download_progress"):
            state = msg.get("state")
            if kind == "download_progress" or state in ("queued", "running"):
                self._adopt_download(dl_id)
        if dl_id != self._dl_active_id:
            return True
        if kind == "download_job":
            self._handle_download_job(msg)
        elif kind == "download_progress":
            self._handle_download_progress(msg)
        elif kind == "download_done":
            self._handle_download_done(msg)
        else:
            self._handle_download_error(msg)
        return True

    def _restore_downloads_from_snapshot(self, msg: dict) -> None:
        """WS 重连：消费快照里的 downloads（缺失/空/坏类型都安全忽略）。"""
        downloads = msg.get("downloads")
        if not isinstance(downloads, list):
            return
        entries = [
            d for d in downloads
            if isinstance(d, dict) and isinstance(d.get("download_id"), str)
        ]
        active = next((d for d in entries if d.get("state") in ("queued", "running")), None)
        if self._dl_active_id is not None:
            mine = next((d for d in entries if d.get("download_id") == self._dl_active_id), None)
            if mine is None:
                return  # 服务端不知情：保守不动本地状态
            state = mine.get("state")
            if state in ("queued", "running"):
                self._handle_download_job(mine)
                pct = mine.get("percent")
                if isinstance(pct, (int, float)):
                    self.dl_progress.setValue(int(round(max(0.0, min(1.0, float(pct))) * 100)))
            elif state == "done":
                self._handle_download_done(mine)
            elif state == "failed":
                self._handle_download_error(mine)
            elif state == "cancelled":
                self._handle_download_job({"state": "cancelled", "download_id": self._dl_active_id})
            return
        if active is not None:
            self._adopt_download(active["download_id"])
            self._handle_download_job(active)
            pct = active.get("percent")
            if isinstance(pct, (int, float)):
                self.dl_progress.setValue(int(round(max(0.0, min(1.0, float(pct))) * 100)))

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
