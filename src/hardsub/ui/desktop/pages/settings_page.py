"""设置页：左侧二级导航 + 右侧卡片（P2.4 视觉重构）。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SimpleCardWidget,
)

from ....runtime.appdirs import data_home, default_data_home, reset_data_dir, set_data_dir
from ..style import PAGE_MARGIN_H, PAGE_MARGIN_V, PAGE_SPACING
from ..widgets.typography import BodyText, HintText, PageTitle, SectionTitle

NAV_ITEMS = ["系统状态", "通用设置", "关于"]


class SettingsPage(QWidget):
    def __init__(self, api_base: str, parent: QWidget | None = None, client=None) -> None:
        super().__init__(parent)
        self.api_base = api_base.rstrip("/")
        self.client = client
        self.setObjectName("settingsPage")

        root = QVBoxLayout(self)
        root.setContentsMargins(PAGE_MARGIN_H, PAGE_MARGIN_V, PAGE_MARGIN_H, PAGE_MARGIN_V)
        root.setSpacing(PAGE_SPACING)

        head = QHBoxLayout()
        head.addWidget(PageTitle("设置", self), 1)
        self.refresh_button = PushButton(FIF.SYNC, "刷新状态", self)
        head.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(20)

        self.nav = QListWidget(self)
        self.nav.setObjectName("settingsNav")
        self.nav.addItems(NAV_ITEMS)
        self.nav.setFixedWidth(168)
        self.nav.setCurrentRow(0)
        body.addWidget(self.nav, 0, Qt.AlignmentFlag.AlignTop)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_status())
        self.stack.addWidget(self._build_general())
        self.stack.addWidget(self._build_about())
        QTimer.singleShot(0, self.load_translate_config)
        body.addWidget(self.stack, 1)

        root.addLayout(body, 1)

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.refresh_button.clicked.connect(self.refresh)
        self._nav_index = {"状态": 0, "通用": 1, "关于": 2}
        if client is not None:
            client.probed.connect(self._on_probed)

    # ------------------------------------------------------------------ 卡片

    def _card(self) -> tuple[SimpleCardWidget, QVBoxLayout]:
        card = SimpleCardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        return card, layout

    def _build_status(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        card, inner = self._card()
        inner.addWidget(SectionTitle("运行环境", card))
        self.v_version = self._kv(inner, card, "版本")
        self.v_gpu = self._kv(inner, card, "GPU")
        self.v_ffmpeg = self._kv(inner, card, "FFmpeg")
        self.v_ollama = self._kv(inner, card, "Ollama")
        row = QHBoxLayout()
        row.addSpacing(88)
        self.ollama_button = PushButton("重启本地 Ollama（带模型目录）", card)
        self.ollama_button.setVisible(False)
        row.addWidget(self.ollama_button, 0)
        row.addStretch(1)
        inner.addLayout(row)
        self.v_runs = self._kv(inner, card, "历史目录")
        layout.addWidget(card)

        hint_card, hint_layout = self._card()
        hint_layout.addWidget(SectionTitle("说明", hint_card))
        hint_layout.addWidget(
            HintText("GPU 不可用时会回退 CPU，擦除速度约慢 10 倍；"
                     "Ollama 未运行时翻译会降级到 Argos 或直通。", hint_card)
        )
        layout.addWidget(hint_card)
        layout.addStretch(1)
        return page

    def _kv(self, parent_layout: QVBoxLayout, parent: QWidget, key: str) -> BodyText:
        row = QHBoxLayout()
        label = HintText(f"{key}", parent)
        label.setFixedWidth(88)
        value = BodyText("—", parent)
        row.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(value, 1)
        parent_layout.addLayout(row)
        return value

    def _build_general(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        card, inner = self._card()
        inner.addWidget(SectionTitle("后端地址", card))
        inner.addWidget(
            HintText("GUI 通过本地 HTTP + WebSocket 驱动流水线；端口冲突时在这里切换。", card)
        )
        row = QHBoxLayout()
        row.setSpacing(10)
        self.api_edit = LineEdit(card)
        self.api_edit.setText(self.api_base)
        self.api_edit.setMinimumHeight(36)
        row.addWidget(self.api_edit, 1)
        self.test_button = PushButton(FIF.LINK, "测试并保存", card)
        self.test_button.setMinimumHeight(36)
        row.addWidget(self.test_button, 0)
        inner.addLayout(row)
        self.conn_hint = HintText("例如 http://127.0.0.1:8765", card)
        inner.addWidget(self.conn_hint)
        layout.addWidget(card)

        # ---- 存储位置：runs / logs 写到哪里，由用户决定
        store, s_layout = self._card()
        s_layout.addWidget(SectionTitle("存储位置", store))
        s_layout.addWidget(
            HintText("历史任务（runs）与日志（logs）都存放在这里。"
                     "若程序装在 C 盘，建议改到空间更大的盘；改动重启后生效。", store)
        )
        self.data_label = BodyText(str(data_home()), store)
        self.data_label.setWordWrap(True)
        s_layout.addWidget(self.data_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.change_dir_button = PushButton(FIF.FOLDER, "更改目录…", store)
        self.reset_dir_button = PushButton(FIF.SYNC, "恢复默认", store)
        btn_row.addWidget(self.change_dir_button, 0)
        btn_row.addWidget(self.reset_dir_button, 0)
        btn_row.addStretch(1)
        s_layout.addLayout(btn_row)
        layout.addWidget(store)

        layout.addStretch(1)

        self.test_button.clicked.connect(self._test_backend)
        self.ollama_button.clicked.connect(self._restart_ollama)
        self.change_dir_button.clicked.connect(self._change_data_dir)
        self.reset_dir_button.clicked.connect(self._reset_data_dir)
        self._build_translate_card(page)

        return page

    # ------------------------------------------------------------------ 存储位置

    def _change_data_dir(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        chosen = QFileDialog.getExistingDirectory(self, "选择数据目录", str(data_home()))
        if not chosen:
            return
        try:
            target = set_data_dir(chosen)
        except OSError as exc:
            InfoBar.error("无法使用该目录", f"{chosen}\n{exc}", duration=8000, parent=self.window())
            return

        self.data_label.setText(str(target))
        # 立刻通知服务端切换 runs 根目录，新任务马上写到新位置（无需重启）
        if self.client is not None:
            self.client.post(
                f"/config/data-dir?path={target.as_posix()}",
                lambda status, body: self._on_data_dir_applied(status, body, target),
            )
        else:
            InfoBar.success("已保存", "重启后生效。", duration=4000, parent=self.window())

    def _on_data_dir_applied(self, status: int, body: dict | None, target) -> None:
        if status == 200:
            InfoBar.success(
                "数据目录已切换",
                f"新任务会写入：{target}\n已有 runs 不会自动迁移。",
                duration=6000,
                parent=self.window(),
            )
        else:
            detail = (body or {}).get("detail") if isinstance(body, dict) else f"HTTP {status}"
            InfoBar.error("切换失败", str(detail), duration=8000, parent=self.window())

    def _reset_data_dir(self) -> None:
        target = reset_data_dir()
        self.data_label.setText(str(target))
        InfoBar.info("已恢复默认", "重启程序后生效。", duration=4000, parent=self.window())

    # ------------------------------------------------------------------ 翻译服务配置

    def _build_translate_card(self, parent: QWidget) -> None:
        card = SimpleCardWidget(parent)
        box = QVBoxLayout(card)
        box.setContentsMargins(20, 16, 20, 16)
        box.setSpacing(10)
        box.addWidget(SectionTitle("翻译服务配置", card))

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        row1.addWidget(HintText("引擎", card))
        self.t_engine = ComboBox(card)
        self.t_engine.addItem("本地 Ollama", userData="ollama")
        self.t_engine.addItem("自定义 API（OpenAI 兼容）", userData="openai")
        self.t_engine.setFixedWidth(230)
        row1.addWidget(self.t_engine)
        row1.addStretch(1)
        box.addLayout(row1)

        # 本地模型
        self.local_box = QWidget(card)
        lb = QHBoxLayout(self.local_box)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(10)
        lb.addWidget(HintText("本地模型", self.local_box))
        self.t_ollama_model = ComboBox(self.local_box)
        self.t_ollama_model.setFixedWidth(230)
        lb.addWidget(self.t_ollama_model)
        self.t_reload_models = PushButton("刷新列表", self.local_box)
        lb.addWidget(self.t_reload_models)
        lb.addStretch(1)
        box.addWidget(self.local_box)

        # 云端配置
        self.cloud_box = QWidget(card)
        cb = QVBoxLayout(self.cloud_box)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(8)

        base_row = QHBoxLayout()
        base_row.setSpacing(10)
        base_row.addWidget(HintText("API Base", self.cloud_box))
        self.t_api_base = LineEdit(self.cloud_box)
        self.t_api_base.setPlaceholderText("https://api.openai.com/v1")
        self.t_api_base.setFixedWidth(380)
        base_row.addWidget(self.t_api_base)
        base_row.addStretch(1)
        cb.addLayout(base_row)

        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        key_row.addWidget(HintText("API Key", self.cloud_box))
        self.t_api_key = PasswordLineEdit(self.cloud_box)   # 自带"小眼睛"切换明文
        self.t_api_key.setPlaceholderText("留空 = 不修改已保存的 Key")
        self.t_api_key.setFixedWidth(380)
        key_row.addWidget(self.t_api_key)
        self.t_key_state = HintText("未配置", self.cloud_box)
        key_row.addWidget(self.t_key_state)
        key_row.addStretch(1)
        cb.addLayout(key_row)

        model_row = QHBoxLayout()
        model_row.setSpacing(10)
        model_row.addWidget(HintText("模型名称", self.cloud_box))
        self.t_model = LineEdit(self.cloud_box)
        self.t_model.setPlaceholderText("gpt-4o-mini / qwen-max / deepseek-chat")
        self.t_model.setFixedWidth(380)
        model_row.addWidget(self.t_model)
        model_row.addStretch(1)
        cb.addLayout(model_row)

        box.addWidget(self.cloud_box)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.t_test = PushButton("测试连接", card)
        self.t_save = PrimaryPushButton("保存配置", card)
        self.t_delete_key = PushButton("清除已存 Key", card)
        buttons.addWidget(self.t_test)
        buttons.addWidget(self.t_save)
        buttons.addWidget(self.t_delete_key)
        buttons.addStretch(1)
        box.addLayout(buttons)

        self.t_hint = HintText("API Key 加密后保存在本机用户配置中，不会明文回传到界面。", card)
        box.addWidget(self.t_hint)

        parent.layout().addWidget(card)

        self.t_engine.currentIndexChanged.connect(self._on_engine_change)
        self.t_reload_models.clicked.connect(self._load_models)
        self.t_test.clicked.connect(self._test_connection)
        self.t_save.clicked.connect(self._save_translate)
        self.t_delete_key.clicked.connect(self._clear_key)

    def _on_engine_change(self, _index: int = 0) -> None:
        is_cloud = self.t_engine.currentData() == "openai"
        self.cloud_box.setVisible(is_cloud)
        self.local_box.setVisible(not is_cloud)
        if not is_cloud:
            self._load_models()

    def _load_models(self) -> None:
        if self.client is None:
            return
        self.client.fetch("/ollama/models", self._on_models)

    def _on_models(self, status: int, payload: dict | None) -> None:
        self.t_ollama_model.clear()
        models = (payload or {}).get("models") or []
        if status != 200 or not models:
            self.t_ollama_model.addItem("（未读取到模型）", userData="")
            self.t_hint.setText("未读取到本地模型：请先点上方「重启本地 Ollama（带模型目录）」")
            return
        for name in models:
            self.t_ollama_model.addItem(name, userData=name)
        self.t_hint.setText(f"已读取 {len(models)} 个本地模型")

    def load_translate_config(self) -> None:
        if self.client is None:
            return
        self.client.fetch("/config/translate", self._on_translate_cfg)

    def _on_translate_cfg(self, status: int, payload: dict | None) -> None:
        if status != 200 or not isinstance(payload, dict):
            return
        engine = payload.get("engine") if payload.get("engine") in ("ollama", "openai") else "ollama"
        idx = self.t_engine.findData(engine)
        if idx >= 0:
            self.t_engine.setCurrentIndex(idx)
        api_base = payload.get("api_base") if isinstance(payload.get("api_base"), str) else ""
        model = payload.get("model") if isinstance(payload.get("model"), str) else ""
        self.t_api_base.setText(api_base)
        self.t_model.setText(model)
        masked = payload.get("api_key_masked") if isinstance(payload.get("api_key_masked"), str) else ""
        self.t_key_state.setText(f"已保存 {masked}" if masked else "未配置")
        self._on_engine_change()
        saved_model = payload.get("ollama_model") or ""
        if saved_model:
            pos = self.t_ollama_model.findData(saved_model)
            if pos >= 0:
                self.t_ollama_model.setCurrentIndex(pos)

    def _payload(self, include_key: bool = True) -> dict:
        data = {
            "engine": self.t_engine.currentData() or "ollama",
            "ollama_model": self.t_ollama_model.currentData() or "",
            "api_base": self.t_api_base.text().strip(),
            "model": self.t_model.text().strip(),
        }
        if include_key:
            key = self.t_api_key.text().strip()
            if key:
                data["api_key"] = key
        return data

    def _save_translate(self) -> None:
        if self.client is None:
            return
        self.client.post_json("/config/translate", self._payload(), self._on_saved)

    def _on_saved(self, status: int, payload: dict | None) -> None:
        if status == 200 and isinstance(payload, dict):
            self.t_api_key.clear()
            masked = payload.get("api_key_masked") or ""
            self.t_key_state.setText(f"已保存 {masked}" if masked else "未配置")
            InfoBar.success("已保存", "翻译服务配置已更新", duration=4000, parent=self.window())
        else:
            detail = (payload or {}).get("detail") if isinstance(payload, dict) else f"HTTP {status}"
            InfoBar.error("保存失败", str(detail), duration=6000, parent=self.window())

    def _test_connection(self) -> None:
        if self.client is None:
            return
        self.t_test.setEnabled(False)
        self.t_hint.setText("正在测试连接…")
        self.client.post_json("/config/translate/test", self._payload(), self._on_tested)

    def _on_tested(self, status: int, payload: dict | None) -> None:
        self.t_test.setEnabled(True)
        data = payload or {}
        ok = status == 200 and data.get("ok")
        latency = data.get("latency_ms")
        if ok:
            self.t_hint.setText(f"连接成功（{latency} ms）")
            InfoBar.success("连接成功", str(data.get("message") or ""), duration=5000, parent=self.window())
        else:
            msg = data.get("message") or data.get("detail") or f"HTTP {status}"
            self.t_hint.setText(f"连接失败：{str(msg)[:160]}")
            InfoBar.error("连接失败", str(msg)[:400], duration=10000, parent=self.window())

    def _clear_key(self) -> None:
        if self.client is None:
            return
        self.client.post_json("/config/translate", {"api_key": "__clear__"}, self._on_saved)

    def _build_about(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        card, inner = self._card()
        inner.addWidget(SectionTitle("硬字幕工坊 v0.1.0-alpha", card))
        for line in (
            "1. 把视频拖到首页虚线框，点击「开始处理」。",
            "2. 全程本地运行：识别 → 擦除 → 翻译 → 重新烧录，不上传任何画面。",
            "3. 完成后点「打开成片」；历史记录里可回看质检报告。",
            "4. 首次使用需先运行 bootstrap_env.ps1 与 bootstrap_ollama.ps1。",
        ):
            inner.addWidget(BodyText(line, card))
        layout.addWidget(card)

        warn_card, warn_layout = self._card()
        warn_layout.addWidget(SectionTitle("已知限制", warn_card))
        warn_layout.addWidget(
            HintText("极少数段落可能擦除不彻底（约 4/19）；不支持卡拉OK逐字动效与滚动字幕。", warn_card)
        )
        layout.addWidget(warn_card)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 数据

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        if self.client is None:
            return
        for label in (self.v_version, self.v_gpu, self.v_ffmpeg, self.v_ollama, self.v_runs):
            label.setText("读取中…")
        self.client.fetch("/health", self._on_health)

    def _on_health(self, status: int, payload: dict | None) -> None:
        if status != 200 or not isinstance(payload, dict):
            self.v_version.setText(f"后端不可用（HTTP {status}）")
            for label in (self.v_gpu, self.v_ffmpeg, self.v_ollama, self.v_runs):
                label.setText("—")
            self.ollama_button.setVisible(False)
            return
        self.v_version.setText(str(payload.get("version", "—")))
        self.v_gpu.setText("可用（CUDA）" if payload.get("gpu") else "不可用（回退 CPU）")
        self.v_ffmpeg.setText("已就绪" if payload.get("ffmpeg_ok") else "缺失，请先 fetch-ffmpeg")
        self.v_runs.setText(str(payload.get("runs_root", "—")))

        models = payload.get("ollama_models")
        models = models if isinstance(models, list) else []
        wanted = payload.get("ollama_model") if isinstance(payload.get("ollama_model"), str) else ""
        if not payload.get("ollama_ok"):
            self.v_ollama.setText("未运行")
            self.ollama_button.setVisible(True)
        elif payload.get("ollama_model_ok"):
            self.v_ollama.setText(f"已连接 · 模型 {len(models)} 个 · {wanted} ✓")
            self.ollama_button.setVisible(False)
            # 模型已恢复：首页那条"翻译服务异常"的告警已经过期，撤掉
            win = self.window()
            clear = getattr(win, "clear_translate_banner", None)
            if callable(clear):
                clear()
        else:
            self.v_ollama.setText(
                f"已连接，但读不到模型（{wanted} 缺失，当前 {len(models)} 个）——翻译会降级为直出"
            )
            self.ollama_button.setVisible(True)

    def _restart_ollama(self) -> None:
        if self.client is None:
            return
        self.ollama_button.setEnabled(False)
        self.v_ollama.setText("正在重启 Ollama（带上模型目录）…")
        self.client.post("/ollama/restart", self._on_ollama_restarted)

    def _on_ollama_restarted(self, status: int, payload: dict | None) -> None:
        self.ollama_button.setEnabled(True)
        if status == 200 and isinstance(payload, dict) and payload.get("ok"):
            models = payload.get("models") or []
            InfoBar.success("Ollama 已重启", f"已加载 {len(models)} 个模型", duration=5000, parent=self.window())
        else:
            detail = (payload or {}).get("error") or (payload or {}).get("detail") or f"HTTP {status}"
            InfoBar.warning(
                "重启后仍未读到模型",
                f"{detail}\n模型目录：{(payload or {}).get('models_dir', '—')}\n"
                "可在命令行执行 `ollama list` 确认；若为空，检查 OLLAMA_MODELS 是否指向模型目录。",
                duration=10000,
                parent=self.window(),
            )
        self.refresh()

    # ------------------------------------------------------------------ 切换

    def _test_backend(self) -> None:
        base = self.api_edit.text().strip().rstrip("/")
        if not base.startswith("http"):
            InfoBar.warning("地址格式不对", "应以 http://127.0.0.1:端口 开头", parent=self.window())
            return
        if self.client is None:
            return
        self.test_button.setEnabled(False)
        self.conn_hint.setText(f"正在测试 {base} …")
        self.client.probe(base)

    def _on_probed(self, ok: bool, message: str) -> None:
        self.test_button.setEnabled(True)
        self.conn_hint.setText(("已切换到 " if ok else "连接失败：") + message)
        if ok:
            InfoBar.success("后端已切换", message, duration=4000, parent=self.window())
            self.refresh()
        else:
            InfoBar.error("连不上这个地址", message, duration=6000, parent=self.window())
