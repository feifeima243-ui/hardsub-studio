"""本地服务端 DTO（P1.1）。

字段全部来自 `runs/<id>/manifest.json` 与 `qc_report.json` 的真实结构，
不造"看起来合理"的字段——GUI 只展示这里有的东西。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class QcSummary(BaseModel):
    passed: bool
    cer: float | None = None
    residual_rate: float | None = None
    n_segments: int | None = None
    issues: int = 0


class RunSummary(BaseModel):
    run_id: str
    created_at: str | None = None
    input_name: str
    input_path: str | None = None
    app_version: str | None = None
    run_dir: str | None = None

    status: Literal["done", "failed", "incomplete", "running"] = "incomplete"
    elapsed_s: float | None = None
    stages_done: int = 0
    stages_total: int = 13

    qc: QcSummary | None = None
    # 逻辑名 → 相对 run 目录的路径（仅包含实际存在的产物）
    artifacts: dict[str, str] = Field(default_factory=dict)
    # 翻译用量（来自 translate_stats.json；老任务没有则为空）
    usage_total_tokens: int | None = None
    usage_prompt_tokens: int | None = None
    usage_completion_tokens: int | None = None
    cost_usd: float | None = None
    cost_cny: float | None = None
    cost_model: str | None = None
    cost_known: bool = False
    # 坏数据降级标记（只增字段，不改变既有字段语义）
    degraded: bool = False
    degraded_reason: str | None = None


class HistoryOut(BaseModel):
    runs: list[RunSummary]
    total: int
    runs_root: str


class HealthOut(BaseModel):
    ok: bool = True
    version: str
    ffmpeg_ok: bool
    ollama_ok: bool
    gpu: bool
    runs_root: str
    # Ollama 的"连上"与"模型可用"是两回事：服务在跑但模型目录没被读到时会返回空列表
    ollama_models: list[str] = Field(default_factory=list)
    ollama_model: str = ""
    ollama_model_ok: bool = False
    ollama_models_dir: str = ""
    # WebSocket 运行统计（只增字段；前端需容忍缺失/为空/多余字段）
    ws: dict[str, int] = Field(default_factory=dict)


class RunRequest(BaseModel):
    video_path: str
    run_dir: str | None = None
    overrides: list[str] = Field(default_factory=list)
    translate_engine: str | None = None      # ollama | openai（覆盖已保存配置）
    ollama_model: str | None = None           # 首页选择的本地模型


class TranslateConfigIn(BaseModel):
    engine: str | None = None
    ollama_model: str | None = None
    api_base: str | None = None
    model: str | None = None
    api_key: str | None = None                # 空 / 缺省 = 保持不变；"__clear__" = 删除


class TranslateConfigOut(BaseModel):
    engine: str
    ollama_model: str = ""
    api_base: str = ""
    model: str = ""
    has_key: bool = False
    api_key_masked: str = ""
    secure_storage: bool = True
    usd_cny: float = 7.2


class OllamaModelsOut(BaseModel):
    ok: bool
    models: list[str] = Field(default_factory=list)
    error: str = ""


class JobOut(BaseModel):
    job_id: str
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    video_name: str
    video_path: str
    run_dir: str
    run_id: str | None = None
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    elapsed_s: float | None = None
    returncode: int | None = None
    error: str | None = None
    queue_position: int | None = None
    log_tail: list[str] = Field(default_factory=list)


class JobListOut(BaseModel):
    jobs: list[JobOut]
    total: int


class SubtitleEdit(BaseModel):
    segment_id: str
    start: float | None = None
    end: float | None = None
    text: str | None = None


class ReburnRequest(BaseModel):
    segments: list[SubtitleEdit] = Field(default_factory=list)
    # True = 用提交的列表整体替换（编辑器语义：表格就是全量字幕）
    # False = 只按 segment_id 增量更新
    replace_all: bool = False


class DownloadRequest(BaseModel):
    """POST /download 的请求体：只允许 url 与可选 cookie_mode。

    extra="forbid"：客户端传 outdir / ydl_opts 等任意字段会被直接拒绝（422）。
    """

    model_config = ConfigDict(extra="forbid")

    url: str
    cookie_mode: str | None = None


class DownloadOut(BaseModel):
    download_id: str
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    url: str
    filename: str | None = None
    downloaded_path: str | None = None
    error: str | None = None
    percent: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    speed: float | None = None
    eta: float | None = None
    queue_position: int | None = None
    created_at: float | None = None
    started_at: float | None = None
    finished_at: float | None = None


class DownloadListOut(BaseModel):
    downloads: list[DownloadOut]
    total: int
