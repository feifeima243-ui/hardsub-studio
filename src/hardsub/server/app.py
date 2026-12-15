"""FastAPI 应用工厂（P1.1：/health + /history）。

只做最小可信集：
- 绑定信息与 runs 根目录由 `create_app()` 注入，便于测试用 tmp_path；
- `probe=False` 时跳过 Ollama/GPU 探测（单测里不碰网络与子进程）。

后续 P1.2~P1.5 在这里挂 `/run`、`/cancel`、`/qc`、`/artifact`、`/ws/progress`。
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import threading

from ..runtime import userconfig
from ..backends.downloader.yt_dlp import DownloadError as _DlError
from ..backends.downloader.yt_dlp import InvalidUrlError as _DlInvalidUrl

logger = logging.getLogger(__name__)
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

from .downloads import DownloadFinished, DownloadManager, DownloadNotFound
from .history import scan_runs
from .jobs import Job, JobManager
from .progress import ProgressTracker
from .ws import Broadcaster, make_ws_router
from .schemas import (
    HealthOut,
    HistoryOut,
    JobListOut,
    JobOut,
    DownloadListOut,
    DownloadOut,
    DownloadRequest,
    OllamaModelsOut,
    ReburnRequest,
    RunRequest,
    TranslateConfigIn,
    TranslateConfigOut,
)

__all__ = ["create_app", "project_root", "default_runs_root", "job_to_dto"]


def project_root() -> Path:
    """源码运行 → 仓库根；冻结运行 → exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def default_runs_root() -> Path:
    """数据目录：装到 Program Files 时自动落到 %LOCALAPPDATA%。"""
    from ..runtime.appdirs import ensure_data_dirs, runs_root

    ensure_data_dirs()
    return runs_root()


def _app_version() -> str:
    try:
        import hardsub

        return str(getattr(hardsub, "__version__", "0.1.0-alpha"))
    except Exception:  # noqa: BLE001
        return "0.1.0-alpha"


def _ffmpeg_path() -> Path | None:
    bundled = project_root() / "tools" / "bin" / "ffmpeg" / "bin" / "ffmpeg.exe"
    if bundled.is_file():
        return bundled
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _num_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _ollama_status(timeout: float = 1.5) -> dict:
    """返回 {"ok", "models", "error"}：ok 只代表服务可达，不代表模型可用。"""
    import json
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read(65536) or b"{}")
        models = [m.get("name") or m.get("model") or "" for m in data.get("models", [])]
        return {"ok": True, "models": [m for m in models if m], "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "models": [], "error": f"{type(exc).__name__}: {exc}"}


def _ollama_ok(timeout: float = 1.0) -> bool:
    import json
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=timeout) as resp:
            json.loads(resp.read(4096) or b"{}")
        return True
    except Exception:  # noqa: BLE001
        return False


def _gpu_ok() -> bool:
    try:
        from ..runtime.gpu import read_gpu_memory

        return read_gpu_memory(0) is not None
    except Exception:  # noqa: BLE001
        return False


def job_to_dto(job: Job, manager: JobManager | None = None, *, tail: int = 80) -> JobOut:
    items = list(job.log)
    return JobOut(
        job_id=job.job_id,
        state=job.state,
        video_name=job.video_name,
        video_path=job.video_path,
        run_dir=str(job.run_dir),
        run_id=job.run_id,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        elapsed_s=job.elapsed(),
        returncode=job.returncode,
        error=job.error,
        queue_position=manager.queue_position(job) if manager else None,
        log_tail=items[-tail:] if tail > 0 else [],
    )


def create_app(
    *,
    runs_root: str | Path | None = None,
    probe: bool = True,
    allow_origins: list[str] | None = None,
    job_manager: JobManager | None = None,
    download_manager: DownloadManager | None = None,
    download_dir: str | Path | None = None,
) -> FastAPI:
    app = FastAPI(title="hardsub-studio", version=_app_version())
    app.state.runs_root = Path(runs_root) if runs_root is not None else default_runs_root()
    app.state.probe = probe
    app.state.job_manager = job_manager
    app.state.jobs_lock = threading.Lock()
    app.state.broadcaster = Broadcaster()
    app.state.tracker = ProgressTracker()
    # 下载目录固定为 <数据目录>/downloads（数据目录 = runs_root 的父目录），不接受客户端指定
    app.state.downloads_root = (
        Path(download_dir)
        if download_dir is not None
        else Path(app.state.runs_root).parent / "downloads"
    )
    app.state.download_manager = download_manager
    app.state.downloads_lock = threading.Lock()
    if download_manager is not None:
        download_manager.set_broadcaster(app.state.broadcaster)

    if allow_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=allow_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    def _translate_plan(engine: str | None, ollama_model: str | None) -> tuple[list[str], dict[str, str]]:
        """把"用哪个引擎"翻译成 CLI overrides + 子进程环境。

        云端 Key **只进环境变量**：命令行会被进程列表看到，且会写进日志。
        """
        saved_engine = userconfig.engine()
        use = (engine or saved_engine or "ollama").strip()
        overrides: list[str] = []
        env: dict[str, str] = {}

        if use == "openai":
            key = userconfig.translate_api_key()
            base = userconfig.api_base()
            model = userconfig.api_model()
            overrides += [
                "translate.backend=openai_compat",
                f"translate.openai_compat.endpoint={base}",
                f"translate.openai_compat.model={model}",
            ]
            if key:
                env["HSR_OPENAI_API_KEY"] = key
        else:
            overrides.append("translate.backend=ollama")
            chosen = (ollama_model or userconfig.ollama_model() or "").strip()
            if chosen:
                overrides.append(f"translate.ollama.model={chosen}")
        return overrides, env

    @app.get("/ollama/models", response_model=OllamaModelsOut)
    def ollama_models() -> OllamaModelsOut:
        status = _ollama_status(timeout=3.0)
        if not status["ok"]:
            return OllamaModelsOut(ok=False, error="Ollama 未运行，请在设置页点「重启本地 Ollama」")
        return OllamaModelsOut(ok=True, models=list(status["models"]))

    @app.get("/config/translate", response_model=TranslateConfigOut)
    def get_translate_config() -> TranslateConfigOut:
        return TranslateConfigOut(**userconfig.get_translate())

    @app.post("/config/translate", response_model=TranslateConfigOut)
    def set_translate_config(req: TranslateConfigIn) -> TranslateConfigOut:
        return TranslateConfigOut(**userconfig.save_translate(req.model_dump(exclude_none=True)))

    @app.post("/config/translate/test")
    def test_translate_config(req: TranslateConfigIn) -> dict:
        """发一句 "Hi" 实测连通性；不影响已保存配置。"""
        import time as _time

        from ..backends.translate.base import TranslateItem

        engine = (req.engine or userconfig.engine() or "ollama").strip()
        started = _time.perf_counter()
        try:
            if engine == "openai":
                from ..backends.translate.openai_compat import OpenAICompatBackend
                from ..config import OpenAICompatCfg

                key = (req.api_key or "").strip() or userconfig.translate_api_key()
                if not key:
                    return {"ok": False, "message": "未填写 API Key", "latency_ms": 0}
                backend = OpenAICompatBackend(
                    cfg=OpenAICompatCfg(
                        endpoint=(req.api_base or userconfig.api_base()),
                        model=(req.model or userconfig.api_model()),
                        api_key=key,
                    ),
                    timeout_s=20,
                    target_lang="zh",
                )
            else:
                from ..backends.translate.ollama import OllamaBackend
                from ..config import load_config

                cfg = load_config(None).translate
                backend = OllamaBackend(
                    cfg=cfg.ollama,
                    model_override=(req.ollama_model or userconfig.ollama_model() or None),
                    timeout_s=30,
                    target_lang="zh",
                )

            out = backend.translate([TranslateItem("s0001", "Hello")])
            elapsed = int((_time.perf_counter() - started) * 1000)
            if not out or not str(out[0]).strip():
                return {"ok": False, "message": "服务返回空结果", "latency_ms": elapsed}
            return {"ok": True, "message": f"连接成功：{str(out[0])[:40]}", "latency_ms": elapsed}
        except Exception as exc:  # noqa: BLE001
            elapsed = int((_time.perf_counter() - started) * 1000)
            return {"ok": False, "message": str(exc)[:400], "latency_ms": elapsed}

    @app.get("/runs/{run_id}/stats")
    def run_stats(run_id: str) -> dict:
        run_dir = app.state.runs_root / run_id
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="run not found")
        stats = run_dir / "stages" / "s70_translate" / "translate" / "translate_stats.json"
        if not stats.is_file():
            raise HTTPException(status_code=404, detail="该任务还没有翻译统计")
        import json as _json_mod

        try:
            data = _json_mod.loads(stats.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("translate_stats.json 损坏（%s）：%s", run_id, exc)
            raise HTTPException(status_code=409, detail="翻译统计文件损坏，已跳过") from exc
        if not isinstance(data, dict):
            raise HTTPException(status_code=409, detail="翻译统计文件内容不是对象，已跳过")
        return data

    @app.get("/health", response_model=HealthOut)
    def health() -> HealthOut:
        status = _ollama_status() if probe else {"ok": False, "models": [], "error": ""}
        try:
            from ..config import load_config

            wanted = load_config(None).translate.ollama.model
        except Exception:  # noqa: BLE001
            wanted = ""
        return HealthOut(
            version=_app_version(),
            ffmpeg_ok=_ffmpeg_path() is not None,
            ollama_ok=bool(status["ok"]),
            gpu=_gpu_ok() if probe else False,
            runs_root=str(app.state.runs_root),
            ollama_models=list(status["models"]),
            ollama_model=wanted,
            ollama_model_ok=bool(wanted) and wanted in status["models"],
            ollama_models_dir=os.environ.get("OLLAMA_MODELS", ""),
            ws=app.state.broadcaster.stats(),
        )

    @app.post("/ollama/restart")
    def restart_ollama() -> dict:
        """带正确 OLLAMA_MODELS 重启本地 Ollama。

        真实场景：Ollama 随登录自启，但那时的环境没有 OLLAMA_MODELS，
        于是服务读的是默认目录、模型列表为空 —— 表现为"已连接但翻译降级"。
        """
        import shutil as _shutil
        import subprocess as _subprocess
        import time as _time

        from ..runtime.appdirs import data_home  # noqa: F401  (保持导入一致性)

        candidates = [
            os.environ.get("HSR_OLLAMA_EXE", ""),
            r"D:\dulizhanziliao\deepseek\ollama_app\ollama.exe",
            _shutil.which("ollama") or "",
        ]
        exe = next((c for c in candidates if c and Path(c).is_file()), "")
        if not exe:
            raise HTTPException(status_code=400, detail="找不到 ollama.exe（可用环境变量 HSR_OLLAMA_EXE 指定）")

        try:
            from ..config import load_config

            models_dir = load_config(None).paths.ollama_models_dir
        except Exception:  # noqa: BLE001
            models_dir = os.environ.get("OLLAMA_MODELS", "")

        # 必须先杀 "ollama app.exe"（托盘守护）：只杀 serve 的话，
        # 守护进程会立刻用**它自己的旧环境**把 serve 拉起来，模型目录依旧是错的。
        for image in ("ollama app.exe", "ollama.exe"):
            _subprocess.run(
                ["taskkill", "/F", "/IM", image],
                capture_output=True, timeout=15,
                creationflags=getattr(_subprocess, "CREATE_NO_WINDOW", 0),
            )
        _time.sleep(2.0)

        env = os.environ.copy()
        env["OLLAMA_MODELS"] = models_dir
        _subprocess.Popen(
            [exe, "serve"], env=env, stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL,
            creationflags=getattr(_subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(_subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        for _ in range(40):
            _time.sleep(0.5)
            st = _ollama_status()
            if st["ok"] and st["models"]:
                return {"ok": True, "models": st["models"], "models_dir": models_dir}
        st = _ollama_status()
        return {"ok": False, "models": st["models"], "models_dir": models_dir, "error": st["error"]}

    @app.get("/history", response_model=HistoryOut)
    def history(limit: int = Query(default=50, ge=1, le=500)) -> HistoryOut:
        try:
            runs = scan_runs(app.state.runs_root, limit=limit)
        except Exception:  # noqa: BLE001 - 扫描器本身异常也不能把接口打成 500
            logger.exception("扫描历史记录失败，返回空列表")
            runs = []
        return HistoryOut(runs=runs, total=len(runs), runs_root=str(app.state.runs_root))

    # ---------------------------------------------------------------- 任务

    def _downloads() -> DownloadManager:
        """懒创建下载管理器：只读接口（/history、/health）不应拉起下载线程。"""
        mgr: DownloadManager | None = app.state.download_manager
        if mgr is None:
            with app.state.downloads_lock:
                mgr = app.state.download_manager
                if mgr is None:
                    root = Path(app.state.downloads_root)
                    root.mkdir(parents=True, exist_ok=True)
                    mgr = DownloadManager(root, broadcaster=app.state.broadcaster)
                    app.state.download_manager = mgr
        return mgr

    def _jobs() -> JobManager:
        """懒创建：只读接口（/health、/history）不应拉起工作线程。"""
        mgr: JobManager | None = app.state.job_manager
        if mgr is None:
            with app.state.jobs_lock:
                mgr = app.state.job_manager
                if mgr is None:
                    mgr = JobManager(runs_root=app.state.runs_root)
                    app.state.job_manager = mgr
        # 注入的 manager 也要接线（测试注入时最容易漏掉这一条）
        _wire(mgr)
        return mgr

    def _wire(mgr: JobManager) -> None:
        """把 JobManager 的事件接到解析器 + WebSocket 广播；幂等。"""
        if getattr(app.state, "wired_manager", None) is mgr:
            return
        broadcaster = app.state.broadcaster
        tracker = app.state.tracker

        def sink(job: Job, event: str) -> None:
            for message in tracker.feed(job, event):
                broadcaster.publish(message)

        mgr.set_event_sink(sink)
        app.state.wired_manager = mgr

    def _downloads_snapshot() -> list[dict]:
        mgr = app.state.download_manager
        return mgr.snapshot() if mgr is not None else []

    app.include_router(
        make_ws_router(
            app.state.broadcaster,
            lambda: [job_to_dto(j, _jobs()).model_dump() for j in _jobs().list()[:20]],
            downloads_provider=_downloads_snapshot,
        )
    )

    @app.post("/config/data-dir")
    def set_data_dir(path: str = Query(..., description="新的数据目录（绝对路径）")) -> dict:
        """运行期切换 runs 根目录：新任务立刻写到新位置，无需重启。

        为什么需要它：GUI 改了目录但服务端还持有旧的 ``runs_root``，
        用户会看到"设置改了、任务还是写到老地方"。
        """
        from ..runtime.appdirs import set_data_dir as persist

        target = Path(path).expanduser()
        try:
            target.mkdir(parents=True, exist_ok=True)
            (target / "runs").mkdir(exist_ok=True)
            probe = target / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"目录不可写：{exc}") from exc

        persist(target)
        app.state.runs_root = target / "runs"
        mgr = app.state.job_manager
        if mgr is not None:
            mgr.runs_root = app.state.runs_root
        # 下载目录跟随数据目录
        app.state.downloads_root = target / "downloads"
        dl_mgr = app.state.download_manager
        if dl_mgr is not None:
            dl_mgr.set_root(app.state.downloads_root)
        return {"ok": True, "runs_root": str(app.state.runs_root)}

    @app.get("/runs/{run_id}/subtitles")
    def run_subtitles(run_id: str) -> dict:
        """读取某次任务的英文字幕，供界面里编辑。"""
        run_dir = app.state.runs_root / run_id
        seg_file = run_dir / "stages" / "s70_translate" / "segments" / "segments_tgt.json"
        if not seg_file.is_file():
            raise HTTPException(status_code=404, detail=f"找不到字幕文件：{seg_file}")
        import json as _json

        try:
            data = _json.loads(seg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("segments_tgt.json 损坏（%s）：%s", run_id, exc)
            raise HTTPException(status_code=409, detail="字幕文件损坏，无法编辑") from exc
        if not isinstance(data, dict):
            raise HTTPException(status_code=409, detail="字幕文件内容不是对象")

        # 给编辑器一个可播放的源：优先用擦除后的 clean_av（与成片画面一致），
        # 没有则退回原始视频。
        manifest_file = run_dir / "manifest.json"
        video_path = ""
        clean = run_dir / "stages" / "s100_mux" / "clean" / "clean_av.mp4"
        if clean.is_file():
            video_path = str(clean)
        elif manifest_file.is_file():
            try:
                video_path = str(_json.loads(manifest_file.read_text(encoding="utf-8")).get("input_path") or "")
            except (OSError, ValueError, AttributeError):
                video_path = ""
        if not Path(video_path).is_file():
            video_path = ""

        # 历史产物读取路径：契约校验失败只降级告警，不影响字幕编辑
        warnings: list[str] = []
        try:
            from ..contracts.subtitles import Subtitles
            from ..orchestrator.stage import validate_artifact

            warnings = validate_artifact(
                seg_file, Subtitles, stage_id="s70_translate", artifact="segments_tgt", strict=False,
            )
        except Exception as exc:  # noqa: BLE001
            warnings = [f"阶段 s70_translate 的产物 segments_tgt 校验器异常：{type(exc).__name__}: {exc}"]
        if warnings:
            logger.warning("字幕文件契约校验降级（%s）：%s", run_id, "；".join(warnings)[:300])

        return {
            "run_id": run_id,
            "warnings": warnings,
            "video_path": video_path,
            "segments": [
                {
                    "segment_id": s.get("segment_id"),
                    "start": _num_or_none(s.get("start")),
                    "end": _num_or_none(s.get("end")),
                    "text": str(s.get("translated_text") or s.get("render_text") or ""),
                }
                for s in (data.get("segments") if isinstance(data.get("segments"), list) else [])
                if isinstance(s, dict)
            ],
        }

    @app.post("/runs/{run_id}/reburn", response_model=JobOut, status_code=202)
    def reburn(run_id: str, req: ReburnRequest) -> JobOut:
        """保存人工修改的字幕并只重跑 S110/S120（几秒出新片）。"""
        import json as _json

        run_dir = app.state.runs_root / run_id
        seg_file = run_dir / "stages" / "s70_translate" / "segments" / "segments_tgt.json"
        manifest_file = run_dir / "manifest.json"
        if not seg_file.is_file():
            raise HTTPException(status_code=404, detail=f"找不到字幕文件：{seg_file}")
        if not manifest_file.is_file():
            raise HTTPException(status_code=404, detail="找不到 manifest.json")

        try:
            data = _json.loads(seg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("segments_tgt.json 损坏（%s）：%s", run_id, exc)
            raise HTTPException(status_code=409, detail="字幕文件损坏，无法重烧") from exc
        if not isinstance(data, dict) or not isinstance(data.get("segments", []), list):
            raise HTTPException(status_code=409, detail="字幕文件结构异常，无法重烧")
        edits = {e.segment_id: e for e in req.segments}
        original = data.get("segments", [])
        by_id = {s.get("segment_id"): s for s in original}
        template = original[0] if original else {}
        changed = 0

        if req.replace_all:
            # 编辑器提交的是"全量字幕"：允许新增行（拆分/插入）与删除行（合并/删除）
            rebuilt: list[dict] = []
            for item in req.segments:
                base = dict(by_id.get(item.segment_id) or {})
                if not base:
                    base = {
                        "segment_id": item.segment_id,
                        "track_id": template.get("track_id", "r00"),
                        "f0": 0,
                        "f1": 0,
                        "source_text": item.text or "",
                        "confidence": 1.0,
                        "bbox": dict(template.get("bbox") or {"x": 0, "y": 0, "w": 1, "h": 1}),
                        "region_type": "subtitle",
                    }
                if item.start is not None:
                    base["start"] = round(float(item.start), 3)
                if item.end is not None:
                    base["end"] = round(float(item.end), 3)
                if item.text is not None:
                    base["translated_text"] = item.text
                base.setdefault("source_text", "")
                rebuilt.append(base)
                changed += 1
            data["segments"] = rebuilt
        else:
            for seg in original:
                edit = edits.get(seg.get("segment_id"))
                if edit is None:
                    continue
                if edit.text is not None:
                    seg["translated_text"] = edit.text
                if edit.start is not None:
                    seg["start"] = float(edit.start)
                if edit.end is not None:
                    seg["end"] = float(edit.end)
                changed += 1

        # 写回前先过一遍契约校验，坏数据不能污染 run 目录
        try:
            from ..contracts.subtitles import Subtitles, VideoMeta
            m = _json.loads((run_dir / "stages" / "s00_probe" / "meta.json").read_text(encoding="utf-8")) \
                if (run_dir / "stages" / "s00_probe" / "meta.json").is_file() else None
            if m:
                Subtitles(video=VideoMeta.model_validate(m), segments=data["segments"])
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"字幕数据不合法：{exc}") from exc

        seg_file.write_text(_json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        manifest = _json.loads(manifest_file.read_text(encoding="utf-8"))
        video = manifest.get("input_path")
        if not video or not Path(video).is_file():
            # 用户可能已删掉原片；此时用流水线里已有的 clean_av 也能重烧
            fallback = run_dir / "stages" / "s100_mux" / "clean" / "clean_av.mp4"
            if fallback.is_file():
                video = str(fallback)
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"源视频不存在且没有可复用的 clean_av：{video}",
                )

        extra = ["--only", "s110_burnin", "--only", "s120_qc", "--force"]
        snapshot = run_dir / "config.used.yaml"
        if snapshot.is_file():
            # 必须复用原任务的配置（模式、字体、底板参数都在里面）
            extra = ["--config", str(snapshot)] + extra

        mgr = _jobs()
        try:
            job = mgr.submit(video, run_dir=run_dir, extra_args=extra)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job_to_dto(job, mgr)

    @app.post("/run", response_model=JobOut, status_code=202)
    def start_run(req: RunRequest) -> JobOut:
        mgr = _jobs()
        engine_overrides, env = _translate_plan(req.translate_engine, req.ollama_model)
        # 请求里显式给的 overrides 优先级最高（例如 burnin.mode）
        overrides = engine_overrides + list(req.overrides)
        try:
            job = mgr.submit(req.video_path, run_dir=req.run_dir, overrides=overrides, env_extra=env)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job_to_dto(job, mgr)

    # ---------------------------------------------------------------- 下载（独立于流水线）

    @app.post("/download", response_model=DownloadOut, status_code=202)
    def start_download(req: DownloadRequest) -> DownloadOut:
        """提交下载任务。只接受 url / cookie_mode；非法 URL/Cookie 直接 400，不入队。"""
        mgr = _downloads()
        try:
            task = mgr.submit(req.url, cookie_mode=req.cookie_mode)
        except (_DlInvalidUrl, _DlError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        dto = mgr.get(task.download_id)
        if dto is None:
            raise HTTPException(status_code=500, detail="下载任务创建后立即丢失")
        return DownloadOut(**dto)

    @app.get("/downloads", response_model=DownloadListOut)
    def list_downloads() -> DownloadListOut:
        mgr = _downloads()
        items = mgr.list()
        return DownloadListOut(downloads=items, total=len(items))

    @app.get("/downloads/{download_id}", response_model=DownloadOut)
    def get_download(download_id: str) -> DownloadOut:
        mgr = _downloads()
        dto = mgr.get(download_id)
        if dto is None:
            raise HTTPException(status_code=404, detail="下载任务不存在")
        return DownloadOut(**dto)

    def _cancel_download(download_id: str) -> DownloadOut:
        mgr = _downloads()
        try:
            dto = mgr.cancel(download_id)
        except DownloadNotFound as exc:
            raise HTTPException(status_code=404, detail="下载任务不存在") from exc
        except DownloadFinished as exc:
            raise HTTPException(status_code=409, detail="下载任务已结束，无法取消") from exc
        return DownloadOut(**dto)

    @app.post("/downloads/{download_id}/cancel", response_model=DownloadOut)
    def cancel_download(download_id: str) -> DownloadOut:
        return _cancel_download(download_id)

    # 兼容计划文档里的单数写法
    @app.post("/download/{download_id}/cancel", response_model=DownloadOut, include_in_schema=False)
    def cancel_download_alias(download_id: str) -> DownloadOut:
        return _cancel_download(download_id)

    @app.get("/jobs", response_model=JobListOut)
    def list_jobs(limit: int = Query(default=50, ge=1, le=500)) -> JobListOut:
        mgr = _jobs()
        jobs = mgr.list()[:limit]
        return JobListOut(jobs=[job_to_dto(j, mgr) for j in jobs], total=len(mgr.list()))

    @app.get("/jobs/{job_id}", response_model=JobOut)
    def get_job(job_id: str) -> JobOut:
        mgr = _jobs()
        job = mgr.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job_to_dto(job, mgr)

    @app.post("/cancel/{job_id}", response_model=JobOut)
    def cancel_job(job_id: str) -> JobOut:
        mgr = _jobs()
        job = mgr.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        if not mgr.cancel(job_id):
            raise HTTPException(status_code=409, detail=f"任务已结束（{job.state}），无法取消")
        return job_to_dto(job, mgr)

    return app
