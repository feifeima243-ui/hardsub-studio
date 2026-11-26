"""hardsub-studio 命令行入口。

分层原则：CLI 只做参数解析与展示，任何业务逻辑都在 stages/ 或 runtime/ 里。
"""

from __future__ import annotations

import json as jsonlib
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional


def _force_utf8() -> None:
    """Windows 控制台默认 cp936/GBK：不改成 UTF-8，中文与 --json 输出会出问题。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            enc = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
            if stream is not None and enc not in ("utf8", "utf8mb4"):
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # pragma: no cover - 某些被重定向的流不可 reconfigure
            pass


_force_utf8()

import typer
from rich import box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .backends.burner.ass_libass import assert_font_loaded
from .config import AppConfig, load_config
from .errors import HsrError, ToolchainError
from .logging_utils import console, file_log, setup_file_log
from .media.ffprobe import probe_video
from .orchestrator.runner import RunOptions, Runner
from .runtime import toolchain
from .runtime.budget import resolve_mem_budget
from .runtime.hwprobe import estimate_runtime, probe_hardware
from .stages import registry

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
    help="hardsub-studio：本地硬字幕 识别 → 擦除 → 翻译(zh→en) → 重烧",
)
stage_app = typer.Typer(no_args_is_help=True, help="阶段管理：列出、单阶段重跑")
app.add_typer(stage_app, name="stage")


# --------------------------------------------------------------------------- helpers


def _load(cfg_path: Optional[Path], sets: Optional[list[str]]) -> AppConfig:
    return load_config(cfg_path, sets or [])


def _fail(exc: HsrError) -> "typer.Exit":
    console.print(f"[bold red]错误[/]: {exc}")
    return typer.Exit(code=exc.exit_code)


def _fmt_gb(value: float) -> str:
    return f"{value:.1f} GB"


def _ok(flag: bool) -> str:
    return "[green]OK[/]" if flag else "[red]MISSING[/]"


def _plain_log(message: str) -> None:
    """日志用 Text 包裹，避免 "[d00_input]" 这类内容被 rich 当成样式标签吃掉。"""
    console.print(Text(message))
    file_log(message)


# --------------------------------------------------------------------------- version


@app.command()
def version() -> None:
    """打印版本。"""
    console.print(f"hardsub-studio [bold]{__version__}[/]")


# --------------------------------------------------------------------------- doctor


@app.command()
def doctor(
    as_json: bool = typer.Option(False, "--json", help="输出机器可读 JSON（CI 用）"),
    video: Optional[Path] = typer.Option(None, "--video", "-v", help="附带该视频的性能预估"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """体检：Python / 硬件 / FFmpeg 能力 / 性能预估。"""
    cfg = _load(cfg_path, None)
    hw = probe_hardware(cfg.runtime.runs_dir)
    budget = resolve_mem_budget(cfg)

    found = None
    caps = None
    ffmpeg_error: str | None = None
    try:
        found = toolchain.find_ffmpeg(cfg.runtime.ffmpeg_path, Path(cfg.runtime.tools_dir))
        if found is not None:
            caps = toolchain.probe_caps(found.exe)
    except ToolchainError as exc:
        ffmpeg_error = str(exc)

    limited = toolchain.scan_limited_builds()

    payload: dict[str, object] = {
        "version": __version__,
        "hardware": hw.as_dict(),
        "memory_budget": {
            "total_mb": budget.total_mb,
            "available_mb": budget.available_mb,
            "frame_buffer_mb": budget.frame_buffer_mb,
            "source": budget.source,
        },
        "ffmpeg": {
            "found": None if found is None else {"path": str(found.exe), "source": found.source},
            "error": ffmpeg_error,
            "capabilities": None if caps is None else caps.as_dict(),
            "capable_of_burn": bool(caps.can_burn) if caps else False,
            "limited_builds": [str(x.exe) for x in limited],
        },
        "checks": {
            "python_311": hw.python_version.startswith("3.11"),
            "in_venv": hw.in_venv,
            "nvidia_gpu": hw.has_nvidia,
            "torch_cuda": hw.torch.usable,
            "ffmpeg_ready": bool(caps and caps.can_burn),
        },
    }

    if video is not None:
        try:
            if caps is None or not caps.ffprobe:
                raise ToolchainError("没有 ffprobe，无法探测视频")
            meta = probe_video(video, caps.ffprobe)
            est = estimate_runtime(
                hw,
                duration_s=meta.duration_s,
                width=meta.display_width,
                height=meta.display_height,
                fps=meta.fps,
            )
            payload["video"] = {
                "path": str(video),
                "resolution": f"{meta.display_width}x{meta.display_height}",
                "fps": meta.fps,
                "duration_s": meta.duration_s,
                "estimate": {
                    "device": est.device,
                    "minutes": round(est.total_minutes, 1),
                    "breakdown": {k: round(v, 2) for k, v in est.breakdown.items()},
                    "caveats": est.caveats,
                },
            }
        except HsrError as exc:
            payload["video"] = {"path": str(video), "error": str(exc)}

    if as_json:
        typer.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2))
        return

    _render_doctor(hw, found, caps, limited, ffmpeg_error, payload.get("video"), budget)


def _render_doctor(hw, found, caps, limited, ffmpeg_error, video_info, budget) -> None:
    console.print(Panel(f"[bold]hardsub-studio[/] {__version__} · 环境体检", box=box.ROUNDED))

    t = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    t.add_column(style="cyan", no_wrap=True)
    t.add_column()
    t.add_row("OS", f"{hw.os_name} {hw.os_version} · {hw.arch}")
    venv = f"  [dim]venv: {hw.venv_path}[/]" if hw.in_venv else "  [yellow](未在 venv 中)[/]"
    py_ok = hw.python_version.startswith("3.11")
    t.add_row(
        "Python",
        f"{hw.python_version}" + ("" if py_ok else " [red](需要 3.11)[/]") + venv,
    )
    t.add_row("CPU", f"{hw.cpu_name} · {hw.cpu_physical}C/{hw.cpu_logical}T")
    t.add_row("RAM", f"{_fmt_gb(hw.ram_total_gb)} [dim](可用 {_fmt_gb(hw.ram_available_gb)})[/]")
    t.add_row(
        "内存预算",
        f"{budget.frame_buffer_mb} MB [dim](抽帧/批处理缓冲上限，{budget.source})"
        + ("" if budget.safe else "  [red]可用内存过低，建议先关掉占内存的程序[/]"),
    )
    t.add_row("磁盘可用", f"{_fmt_gb(hw.disk_free_gb)}  [dim]{hw.disk_path}[/]")
    if hw.gpus:
        for g in hw.gpus:
            cc = f" · sm_{g.compute_cap.replace('.', '')}" if g.compute_cap else ""
            t.add_row(
                f"GPU {g.index}",
                f"{g.name} · {g.total_mb} MB [dim](空闲 {g.free_mb} MB · 驱动 {g.driver}{cc})[/]",
            )
    else:
        t.add_row("GPU", "[yellow]未检测到 NVIDIA GPU[/]")
    torch_txt = (
        f"{hw.torch.version} · CUDA {hw.torch.cuda_version} 可用"
        if hw.torch.usable
        else ("已安装但 CUDA 不可用" if hw.torch.installed else "[dim]未安装（M5 才需要，见 requirements/gpu.in）[/]")
    )
    t.add_row("Torch", torch_txt)
    console.print(t)

    ft = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    ft.add_column(style="cyan", no_wrap=True)
    ft.add_column()
    if ffmpeg_error:
        ft.add_row("状态", f"[red]{ffmpeg_error.splitlines()[0]}[/]")
    elif found is None:
        ft.add_row("状态", "[red]未找到[/]  → [bold]hsr fetch-ffmpeg --allow-network[/]")
    else:
        ft.add_row("路径", f"{found.exe} [dim]({found.source})[/]")
        assert caps is not None
        ft.add_row("版本", caps.version_line)
        ft.add_row(
            "烧录能力",
            "  ".join(
                [
                    f"subtitles={_ok(caps.subtitle_filter)}",
                    f"ass={_ok(caps.ass_filter)}",
                    f"libx264={_ok(caps.libx264_encoder)}",
                    f"fontconfig={_ok(caps.fontconfig)}",
                    f"ffprobe={_ok(bool(caps.ffprobe))}",
                ]
            ),
        )
        for w in caps.warnings:
            ft.add_row("警告", f"[yellow]{w}[/]")
    for lb in limited:
        if found is not None and Path(lb.exe) == found.exe:
            continue
        ft.add_row(
            "发现其他 ffmpeg",
            f"[dim]{lb.exe}[/] [yellow](应用自带，能力未验证，不会自动使用)[/]",
        )
    console.print(ft)

    if "video" in (video_info or {}) and video_info and "estimate" in video_info:
        est = video_info["estimate"]
        console.print(
            Panel(
                f"分辨率 {video_info['resolution']} · {video_info['fps']:.0f}fps · "
                f"{video_info['duration_s']:.1f}s\n"
                f"预估总耗时约 [bold]{est['minutes']} 分钟[/]（device={est['device']}）\n"
                + "\n".join(f"[yellow]· {c}[/]" for c in est["caveats"]),
                title="性能预估",
                box=box.ROUNDED,
            )
        )
    elif video_info and "error" in (video_info or {}):
        console.print(f"[yellow]视频探测失败[/]: {video_info['error']}")

    if found is None:
        console.print("\n[bold]下一步[/]: hsr fetch-ffmpeg --allow-network")
    elif hw.torch.installed and hw.has_nvidia and not hw.torch.cuda_available:
        console.print(
            "\n[yellow]提示[/]: 检测到 NVIDIA GPU 但 torch 未启用 CUDA（RTX 50 系需 cu128 轮子）"
        )


# --------------------------------------------------------------------------- fetch-ffmpeg


@app.command("fetch-ffmpeg")
def fetch_ffmpeg(
    allow_network: bool = typer.Option(False, "--allow-network", help="显式允许联网下载"),
    force: bool = typer.Option(False, "--force", help="重新下载并覆盖"),
    build: str = typer.Option("gyan", "--build", help=f"构建源: {', '.join(toolchain.BUILDS)}"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """下载并安装内置 FFmpeg（校验 sha256 + 探测烧录能力）。"""
    cfg = _load(cfg_path, None)
    if build not in toolchain.BUILDS:
        console.print(f"[red]未知构建源[/]: {build}")
        raise typer.Exit(code=2)

    state = {"bucket": -1}

    def on_progress(done: int, total: int) -> None:
        if not total:
            console.print("  连接中 ...")
            return
        pct = done * 100 / total
        bucket = int(pct // 5)  # 每 5% 打一行，重定向到日志文件也清爽
        if bucket != state["bucket"]:
            state["bucket"] = bucket
            console.print(f"  下载 {pct:5.1f}%  ({done / 1e6:6.1f}/{total / 1e6:.1f} MB)")

    try:
        exe = toolchain.install_ffmpeg(
            Path(cfg.runtime.tools_dir),
            toolchain.BUILDS[build],
            allow_network=allow_network,
            force=force,
            on_progress=on_progress,
        )
    except HsrError as exc:
        console.print()
        raise _fail(exc)
    console.print()
    caps = toolchain.probe_caps(exe)
    console.print(f"[green]已安装[/]: {exe}")
    console.print(f"  版本: {caps.version_line}")
    console.print(f"  烧录能力: {'可用' if caps.can_burn else '[red]不可用[/]  ' + '; '.join(caps.warnings)}")


# --------------------------------------------------------------------------- probe


@app.command()
def probe(
    input: Path = typer.Option(..., "--input", "-i", exists=True, dir_okay=False, help="视频文件"),
    as_json: bool = typer.Option(False, "--json"),
    save: Optional[Path] = typer.Option(None, "--save", help="把 VideoMeta JSON 写到指定文件"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """只跑 S00：ffprobe → VideoMeta。"""
    cfg = _load(cfg_path, None)
    try:
        found = toolchain.find_ffmpeg(cfg.runtime.ffmpeg_path, Path(cfg.runtime.tools_dir))
        if found is None or found.probe is None:
            raise ToolchainError("需要 ffprobe。先执行: hsr fetch-ffmpeg --allow-network")
        meta = probe_video(input, found.probe)
    except HsrError as exc:
        raise _fail(exc)

    if save:
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_text(meta.model_dump_json(indent=2), encoding="utf-8")
    if as_json:
        typer.echo(meta.model_dump_json(indent=2))
        return

    t = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    t.add_column(style="cyan", no_wrap=True)
    t.add_column()
    t.add_row("文件", meta.path)
    t.add_row("容器", f"{meta.container} · {meta.size_bytes / 1e6:.2f} MB")
    t.add_row("时长", f"{meta.duration_s:.3f}s")
    t.add_row(
        "视频",
        f"{meta.display_width}x{meta.display_height}"
        + (f" (存储 {meta.video.width}x{meta.video.height}, rotation={meta.rotation})" if meta.rotation else "")
        + f" · {meta.fps:g}fps · {meta.video.codec_name}"
        + (f" · {meta.video.nb_frames} 帧" if meta.video.nb_frames else ""),
    )
    t.add_row("色彩", f"{meta.video.pix_fmt} / {meta.video.color_space} / {meta.video.color_range}")
    if meta.audio:
        a = meta.audio
        t.add_row("音频", f"{a.codec_name} · {a.sample_rate} Hz · {a.channels}ch · {a.channel_layout}")
    else:
        t.add_row("音频", "[yellow]无音轨（ASR 将跳过）[/]")
    console.print(t)


# --------------------------------------------------------------------------- run


@app.command()
def run(
    input: Optional[Path] = typer.Option(None, "--input", "-i", exists=True, dir_okay=False),
    demo: bool = typer.Option(False, "--demo", help="跑内置演示流水线（验证缓存机制）"),
    run_dir: Optional[Path] = typer.Option(None, "--run-dir", help="指定 run 目录（断点续跑）"),
    force: bool = typer.Option(False, "--force", help="忽略缓存，全部重跑"),
    verify: bool = typer.Option(False, "--verify", help="缓存命中前逐文件校验 sha256"),
    only: Optional[list[str]] = typer.Option(None, "--only", help="只跑指定阶段（可多次）"),
    stop_after: Optional[str] = typer.Option(None, "--stop-after", help="跑到指定阶段后停止"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只打印计划，不执行"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
    sets: Optional[list[str]] = typer.Option(None, "--set", help="覆盖配置，如 --set ocr.min_conf=0.7"),
) -> None:
    """执行流水线（M0 目前只注册了 s00_probe）。"""
    cfg = _load(cfg_path, sets)
    if not demo and input is None:
        console.print("[red]缺少 --input（或用 --demo 跑演示）[/]")
        raise typer.Exit(code=2)

    log_file = None
    if run_dir is not None:
        log_file = Path(run_dir) / "logs" / "run.log"
    setup_file_log(log_file) if log_file else None

    if run_dir is None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        stem = "demo" if demo else Path(input).stem
        run_dir = Path(cfg.runtime.runs_dir) / f"{ts}_{stem}"  # type: ignore[arg-type]
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    pipeline = registry.build_demo_pipeline(cfg) if demo else registry.build_pipeline(cfg)
    opts = RunOptions(
        force=force,
        verify=verify,
        only=set(only) if only else None,
        stop_after=stop_after,
        dry_run=dry_run,
    )
    runner = Runner(cfg, run_dir, pipeline, opts, log_fn=_plain_log, app_version=__version__)
    try:
        runner.prepare(str(input) if input else "")
        result = runner.run()
    except HsrError as exc:
        raise _fail(exc)

    t = Table(box=box.SIMPLE, title=f"run: {run_dir}", title_justify="left")
    t.add_column("stage", style="cyan", no_wrap=True)
    t.add_column("状态")
    t.add_column("耗时", justify="right")
    for sid in pipeline.ids:
        status = result.outcomes.get(sid, "pending")
        color = {"done": "green", "skipped": "dim", "failed": "red"}.get(status, "yellow")
        rec = result.manifest.stages.get(sid)
        dur = f"{rec.duration_s:.2f}s" if rec and rec.duration_s else "-"
        t.add_row(sid, f"[{color}]{status}[/]", dur)
    console.print(t)
    console.print(
        f"执行 {len(result.ran)} 个 / 跳过 {len(result.skipped)} 个 · 总计 {result.elapsed_s:.2f}s"
    )
    console.print(f"产物目录: [bold]{run_dir}[/]")


# --------------------------------------------------------------------------- stage


@stage_app.command("list")
def stage_list() -> None:
    """列出阶段与里程碑归属。"""
    implemented = {row["id"] for row in registry.describe()}
    t = Table(box=box.SIMPLE, title="阶段")
    t.add_column("id", style="cyan", no_wrap=True)
    t.add_column("名称")
    t.add_column("里程碑", no_wrap=True)
    t.add_column("依赖", no_wrap=True)
    t.add_column("状态", no_wrap=True)
    for sid, milestone in registry.MILESTONE_OF.items():
        row = next((r for r in registry.describe() if r["id"] == sid), None)
        t.add_row(
            sid,
            row["title"] if row else "[dim]（未实现）[/]",
            milestone,
            row["deps"] if row else "-",
            "[green]已实现[/]" if sid in implemented else "[dim]计划中[/]",
        )
    console.print(t)


def _resolve_run_dir(run_dir: Optional[Path]) -> Path:
    if run_dir is not None:
        return Path(run_dir)
    base = Path("runs")
    if not base.exists():
        console.print("[red]没有 runs/ 目录，请用 --run-dir 指定[/]")
        raise typer.Exit(code=2)
    candidates = sorted([p for p in base.iterdir() if (p / "manifest.json").exists()])
    if not candidates:
        console.print("[red]runs/ 下没有可用的 run[/]")
        raise typer.Exit(code=2)
    return candidates[-1]


@stage_app.command("run")
def stage_run(
    stage_id: str = typer.Argument(..., help="阶段 id，如 s00_probe"),
    run_dir: Optional[Path] = typer.Option(None, "--run-dir"),
    force: bool = typer.Option(True, "--force/--no-force", help="默认强制重跑该阶段"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
    sets: Optional[list[str]] = typer.Option(None, "--set"),
) -> None:
    """在已有 run 上重跑单个阶段（含其依赖的缓存判定）。"""
    cfg = _load(cfg_path, sets)
    rd = _resolve_run_dir(run_dir)
    pipeline = registry.build_pipeline(cfg)
    if stage_id not in pipeline:
        console.print(f"[red]未注册的阶段[/]: {stage_id}")
        raise typer.Exit(code=2)
    setup_file_log(rd / "logs" / "run.log")
    runner = Runner(
        cfg, rd, pipeline, RunOptions(force=force, only={stage_id}), log_fn=_plain_log, app_version=__version__
    )
    try:
        runner.prepare("")
        result = runner.run()
    except HsrError as exc:
        raise _fail(exc)
    console.print(f"{stage_id}: {result.outcomes.get(stage_id, 'pending')}")


# --------------------------------------------------------------------------- review / fontcheck


@app.command()
def review(
    run_dir: Optional[Path] = typer.Option(None, "--run-dir"),
    show_titles: bool = typer.Option(False, "--show-titles", help="默认折叠 title 轨迹"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """本地 Review UI：浏览片段 + 勾选排除（不做复杂编辑）。"""
    cfg = _load(cfg_path, None)
    rd = _resolve_run_dir(run_dir)
    if not (rd / "stages" / "s40_segment" / "segments" / "segments_src.json").exists():
        console.print("[red]该 run 还没有 segments_src.json，先跑 hsr run[/]")
        raise typer.Exit(code=2)
    if show_titles:
        cfg.review.show_title_by_default = True
    from .ui.app import launch  # 延迟 import：gradio 很重

    console.print(f"启动 Review UI: http://{cfg.ui.host}:{cfg.ui.port}")
    launch(rd, cfg)


@app.command("fontcheck")
def fontcheck(
    family: str = typer.Option(..., "--family", "-f", help="字体族名，如 'Noto Serif CJK SC'"),
    font_file: Optional[Path] = typer.Option(None, "--font-file", help="字体文件；给了就把它所在目录作为 fontsdir"),
    cfg_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """验证 libass 是否**真的**加载了指定字体（防静默回退到 Arial）。"""
    cfg = _load(cfg_path, None)
    try:
        found = toolchain.find_ffmpeg(cfg.runtime.ffmpeg_path, Path(cfg.runtime.tools_dir))
        if found is None:
            raise ToolchainError("需要 ffmpeg。先执行: hsr fetch-ffmpeg --allow-network")
        fontsdir = font_file.parent if font_file else (Path(cfg.fonts.fonts_dir) if Path(cfg.fonts.fonts_dir).exists() else None)
        res = assert_font_loaded(found.exe, family, fontsdir=fontsdir)
    except HsrError as exc:
        raise _fail(exc)

    console.print("[green]字体加载正常[/]")
    for m in res.matches:
        console.print(f"  fontselect: {m.raw}")


@app.command("export-srt")
def export_srt(
    run_dir: Optional[Path] = typer.Option(None, "--run-dir"),
    out: Optional[Path] = typer.Option(None, "--out", help="输出路径；默认 runs/<id>/subs/<which>.srt"),
    which: str = typer.Option("src", "--which", help="src=M2 分段（标注起点推荐）/ final=M3 对齐后"),
) -> None:
    """把结果导出成 SRT（人工标注 GT 的起点）。

    默认写到 ``runs/<id>/subs/src.srt``：这是架构里约定的字幕产物目录，
    人工标注时从这里复制到 ``tests/fixtures/gt/<video>.srt`` 再改。
    """
    from .contracts.subtitles import Subtitles
    from .subs.srt import SrtCue, save_srt

    rd = _resolve_run_dir(run_dir)
    candidates = {
        "final": [
            rd / "stages" / "s60_align" / "segments" / "segments_final.json",
            rd / "segments" / "segments_final.json",
        ],
        "src": [
            rd / "stages" / "s40_segment" / "segments" / "segments_src.json",
            rd / "segments" / "segments_src.json",
        ],
    }
    if which not in candidates:
        console.print("[red]--which 只能是 src 或 final[/]")
        raise typer.Exit(code=2)
    p = next((c for c in candidates[which] if c.exists()), None)
    if p is None:
        console.print(f"[red]找不到 {which} 产物，先跑 hsr run[/]")
        raise typer.Exit(code=2)

    subs = Subtitles.model_validate_json(p.read_text(encoding="utf-8"))
    cues = [
        SrtCue(index=i, start=s.start, end=s.end, text=s.source_text)
        for i, s in enumerate(subs.segments, 1)
    ]
    target = out or (rd / "subs" / f"{which}.srt")
    save_srt(cues, target)
    console.print(f"已导出 {len(cues)} 条 -> [bold]{target}[/]")


# --------------------------------------------------------------------------- serve


@app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="只允许本机回环，切勿改成 0.0.0.0"),
    port: int = typer.Option(8765, "--port", "-p", help="端口；0 = 由系统分配空闲端口"),
    runs_dir: Optional[Path] = typer.Option(None, "--runs-dir", help="历史记录根目录，默认 ./runs"),
    reload: bool = typer.Option(False, "--reload", help="开发用热重载"),
) -> None:
    """启动本地 GUI 后端（FastAPI）。

    GUI 通过 HTTP + WebSocket 访问本服务；服务本身不含任何模型，只是流水线的外壳。
    """
    import uvicorn

    from .server.app import create_app, default_runs_root

    root = runs_dir or default_runs_root()
    instance = create_app(runs_root=root, probe=True)
    console.print(f"[bold]hardsub serve[/]  runs_root={root}")
    console.print(f"  绑定 [cyan]http://{host}:{port}[/]  (Ctrl+C 停止)")
    uvicorn.run(instance, host=host, port=port, reload=reload, log_level="info")


# --------------------------------------------------------------------------- entry


def main() -> None:  # pragma: no cover
    try:
        app()
    except HsrError as exc:
        console.print(f"[bold red]错误[/]: {exc}")
        raise SystemExit(exc.exit_code) from exc


if __name__ == "__main__":  # pragma: no cover
    main()
