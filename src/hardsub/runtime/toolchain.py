"""FFmpeg 工具链：发现 / 能力探测 / 下载 / 校验 / 安装。

为什么要自己管 FFmpeg：
- 用户机器上大概率没有（本机就是）。
- 系统里可能存在"阉割版"（例如剪映自带的 ffmpeg 没有 libass，烧字幕会静默失败）。
  这类二进制只报告、绝不自动采用。
- 烧录依赖 ``subtitles``/``ass`` 滤镜 + ``libx264``，必须显式校验能力，不能只看"能不能跑"。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..errors import ToolchainError

# --------------------------------------------------------------------------- 构建清单

@dataclass(frozen=True)
class FfmpegBuild:
    """一个可选下载源。sha256 为 None 时从 sha256_url 取（同源校验，弱于硬编码但好过没有）。"""

    id: str
    label: str
    url: str
    sha256_url: str | None = None
    sha256: str | None = None
    min_size: int = 60_000_000
    notes: str = ""


BUILDS: dict[str, FfmpegBuild] = {
    "gyan": FfmpegBuild(
        id="gyan",
        label="gyan.dev release-essentials (Windows x64, 含 libass/libx264)",
        url="https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        sha256_url="https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256",
        min_size=80_000_000,
        notes="滚动更新；首次安装后会把哈希钉住，用于后续一致性校验",
    ),
}


# --------------------------------------------------------------------------- 发现


@dataclass
class FoundFfmpeg:
    exe: Path
    source: str  # "config" | "env" | "toolchain" | "path" | "known-app"

    @property
    def probe(self) -> Path | None:
        for name in ("ffprobe.exe", "ffprobe"):
            cand = self.exe.with_name(name)
            if cand.exists():
                return cand
        return None


@dataclass
class FfmpegCaps:
    exe: str
    version_line: str
    subtitle_filter: bool = False
    ass_filter: bool = False
    drawtext_filter: bool = False
    libx264_encoder: bool = False
    fontconfig: bool = False
    build_config: str = ""
    ffprobe: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def can_burn(self) -> bool:
        return self.subtitle_filter and self.ass_filter and self.libx264_encoder

    def as_dict(self) -> dict[str, object]:
        d = asdict(self)
        d.pop("build_config", None)  # 太长，单独给
        return d


def _which(name: str) -> Path | None:
    found = shutil.which(name)
    return Path(found) if found else None


def find_ffmpeg(explicit: str | None, tools_dir: Path) -> FoundFfmpeg | None:
    """解析顺序：配置 > 环境变量 > 内工具链 > PATH。"""
    if explicit:
        p = Path(explicit).expanduser()
        if not p.exists():
            raise ToolchainError(f"配置里的 runtime.ffmpeg_path 不存在: {p}")
        return FoundFfmpeg(p, "config")

    env = os.environ.get("HSR_FFMPEG")
    if env:
        p = Path(env).expanduser()
        if p.exists():
            return FoundFfmpeg(p, "env")

    bundled = tools_dir / "bin" / "ffmpeg" / "bin" / "ffmpeg.exe"
    if bundled.exists():
        return FoundFfmpeg(bundled, "toolchain")

    for name in ("ffmpeg.exe", "ffmpeg"):
        onpath = _which(name)
        if onpath:
            return FoundFfmpeg(onpath, "path")
    return None


def scan_limited_builds() -> list[FoundFfmpeg]:
    """扫描已知的"应用自带 ffmpeg"（仅供 doctor 提示，绝不自动使用）。

    只按固定深度 glob，不做全盘 rglob——doctor 必须秒回。
    """
    patterns = [
        ("LOCALAPPDATA", "JianyingPro/Apps/*/ffmpeg.exe"),
        ("LOCALAPPDATA", "JianyingPro/*/ffmpeg.exe"),
        ("LOCALAPPDATA", "CapCut/*/ffmpeg.exe"),
        ("LOCALAPPDATA", "Programs/*/*/ffmpeg.exe"),
        ("PROGRAMFILES", "*/bin/ffmpeg.exe"),
    ]
    hits: list[FoundFfmpeg] = []
    seen: set[str] = set()
    for env_key, pattern in patterns:
        root = os.environ.get(env_key)
        if not root:
            continue
        base = Path(root)
        if not base.exists():
            continue
        try:
            for exe in base.glob(pattern):
                key = str(exe).lower()
                if key in seen:
                    continue
                seen.add(key)
                hits.append(FoundFfmpeg(exe, "known-app"))
        except (OSError, PermissionError):
            continue
    return hits[:5]


# --------------------------------------------------------------------------- 能力探测


def probe_caps(exe: Path | str) -> FfmpegCaps:
    exe = Path(exe)
    try:
        out = subprocess.run(
            [str(exe), "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise ToolchainError(f"无法执行 ffmpeg: {exe}\n{exc}") from exc
    if out.returncode != 0:
        raise ToolchainError(f"ffmpeg -version 失败（{out.returncode}）: {exe}\n{out.stderr[:800]}")

    text = out.stdout
    first_line = text.splitlines()[0] if text else ""
    cfg_match = re.search(r"configuration:\s*(.+)", text)
    build_config = cfg_match.group(1) if cfg_match else ""

    filters = _run_capture(exe, ["-hide_banner", "-filters"]) or ""
    encoders = _run_capture(exe, ["-hide_banner", "-encoders"]) or ""

    def has_filter(name: str) -> bool:
        return re.search(rf"^\s*\S+\s+{re.escape(name)}\s", filters, re.MULTILINE) is not None

    caps = FfmpegCaps(
        exe=str(exe),
        version_line=first_line,
        subtitle_filter=has_filter("subtitles"),
        ass_filter=has_filter("ass"),
        drawtext_filter=has_filter("drawtext"),
        libx264_encoder=re.search(r"^\s*\S+\s+libx264\s", encoders, re.MULTILINE) is not None,
        fontconfig="--enable-libfontconfig" in build_config,
        build_config=build_config,
        ffprobe=str(p) if (p := _find_probe(exe)) else None,
    )
    if not caps.can_burn:
        missing = [
            n
            for n, ok in (
                ("subtitles 滤镜", caps.subtitle_filter),
                ("ass 滤镜", caps.ass_filter),
                ("libx264 编码器", caps.libx264_encoder),
            )
            if not ok
        ]
        caps.warnings.append("缺少 " + "、".join(missing) + "，无法完成字幕烧录")
    if not caps.ffprobe:
        caps.warnings.append("缺少 ffprobe，probe 阶段不可用")
    if not caps.fontconfig:
        caps.warnings.append(
            "该构建未启用 fontconfig：fontsdir 仍可用（M1 已实测），但字体找不到时 libass 会"
            "静默回退到 Arial 且不报错；M6 必须解析 fontselect 日志做断言"
        )
    return caps


def _find_probe(exe: Path) -> Path | None:
    for name in ("ffprobe.exe", "ffprobe"):
        cand = exe.with_name(name)
        if cand.exists():
            return cand
    return _which("ffprobe")


def _run_capture(exe: Path, args: list[str]) -> str | None:
    try:
        out = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            text=True,
            timeout=30,
            encoding="utf-8",
            errors="replace",
        )
        return out.stdout
    except (OSError, subprocess.SubprocessError):
        return None


# --------------------------------------------------------------------------- 下载安装


def _sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _download(url: str, dest: Path, *, on_progress=None, timeout: int = 60) -> None:
    """断点续传下载：已存在 .part 时用 Range 续传，避免慢速网络下前功尽弃。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    offset = tmp.stat().st_size if tmp.exists() else 0

    headers = {"User-Agent": "hardsub-studio/0.1"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:  # 已经下完
            tmp.replace(dest)
            return
        raise ToolchainError(f"下载失败 HTTP {exc.code}: {url}") from exc

    with resp:
        if offset and resp.status != 206:
            offset = 0  # 服务端不支持断点续传，从头来
        total = int(resp.headers.get("Content-Length") or 0) + offset
        done = offset
        mode = "ab" if offset else "wb"
        if on_progress:
            on_progress(done, total)
        with tmp.open(mode) as fh:
            while True:
                block = resp.read(1 << 20)
                if not block:
                    break
                fh.write(block)
                done += len(block)
                if on_progress:
                    on_progress(done, total)
    tmp.replace(dest)


def _fetch_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "hardsub-studio/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def install_ffmpeg(
    tools_dir: Path,
    build: FfmpegBuild = BUILDS["gyan"],
    *,
    allow_network: bool = False,
    force: bool = False,
    on_progress=None,
) -> Path:
    """下载并安装到 tools/bin/ffmpeg，返回 ffmpeg.exe。"""
    if not allow_network:
        raise ToolchainError(
            "下载 FFmpeg 需要网络。请加 --allow-network，或在 config 里设置 runtime.ffmpeg_path。"
        )

    tools_dir = Path(tools_dir)
    dest_dir = tools_dir / "bin" / "ffmpeg"
    exe = dest_dir / "bin" / "ffmpeg.exe"
    if exe.exists() and not force:
        return exe

    downloads = tools_dir / "downloads"
    archive = downloads / f"ffmpeg-{build.id}.zip"
    pin_file = dest_dir / ".pinned.sha256"

    # 1) 期望哈希：本地 pin > 清单硬编码 > 官方 sha256 文件
    expected = build.sha256
    if pin_file.exists():
        expected = pin_file.read_text(encoding="utf-8").strip()
    if not expected and build.sha256_url:
        raw = _fetch_text(build.sha256_url)
        m = re.search(r"\b([0-9a-fA-F]{64})\b", raw)
        if not m:
            raise ToolchainError(f"无法从 {build.sha256_url} 解析 sha256")
        expected = m.group(1).lower()

    # 2) 下载
    if force or not archive.exists():
        if on_progress:
            on_progress(0, 0)
        _download(build.url, archive, on_progress=on_progress)

    # 3) 校验
    actual = _sha256_file(archive)
    if expected and actual != expected:
        raise ToolchainError(
            f"FFmpeg 压缩包校验失败\n  期望 {expected}\n  实际 {actual}\n"
            f"若是官方构建升级，请加 --force 并删除 {pin_file}"
        )
    if archive.stat().st_size < build.min_size:
        raise ToolchainError(f"压缩包尺寸异常（{archive.stat().st_size} bytes），疑似下载不完整或错误页面")

    # 4) 解压
    tmp_dir = tools_dir / "_tmp" / "ffmpeg"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(tmp_dir)

    inner_bin = next((p for p in tmp_dir.rglob("bin/ffmpeg.exe")), None)
    if inner_bin is None:
        raise ToolchainError("压缩包里找不到 bin/ffmpeg.exe")

    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(inner_bin.parent.parent), str(dest_dir))
    shutil.rmtree(tmp_dir, ignore_errors=True)

    # 5) 记录
    pin_file.write_text(actual, encoding="utf-8")
    caps = probe_caps(exe)
    (dest_dir / "BUILD.json").write_text(
        json.dumps(
            {
                "build": build.id,
                "label": build.label,
                "source_url": build.url,
                "sha256": actual,
                "installed_by": "hardsub-studio",
                "version_line": caps.version_line,
                "capabilities": {
                    "subtitles": caps.subtitle_filter,
                    "ass": caps.ass_filter,
                    "drawtext": caps.drawtext_filter,
                    "libx264": caps.libx264_encoder,
                    "fontconfig": caps.fontconfig,
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return exe


def resolve(cfg_runtime, *, require_burn: bool = False) -> tuple[Path, FfmpegCaps]:
    """发现 + 探测；require_burn=True 时能力不足直接报错。"""
    tools_dir = Path(cfg_runtime.tools_dir)
    found = find_ffmpeg(cfg_runtime.ffmpeg_path, tools_dir)
    if found is None:
        raise ToolchainError(
            "未找到 ffmpeg。执行以下任一操作：\n"
            "  hsr fetch-ffmpeg --allow-network   （推荐，安装到 tools/bin/ffmpeg）\n"
            "  或在 configs/default.yaml 设置 runtime.ffmpeg_path"
        )
    caps = probe_caps(found.exe)
    if require_burn and not caps.can_burn:
        raise ToolchainError(
            f"当前 ffmpeg 不支持烧录（{found.exe}）：" + "；".join(caps.warnings)
        )
    return found.exe, caps


def python_bits() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
