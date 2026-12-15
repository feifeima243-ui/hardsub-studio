# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：onedir 打包桌面版。

设计取舍：
- **onedir 而不是 onefile**：onefile 每次启动要解压 100+ MB 到临时目录，
  首启 5~10 秒，而且极易被杀软误报；
- **不打模型**：LaMa / Ollama / whisper 权重仍在首次运行时下载（放到用户配置的 D 盘）；
- **不打 ffmpeg**：体积大且需按平台下载；构建脚本会把现有 ``tools/bin/ffmpeg`` 复制到 dist。
"""

import sys
import sysconfig
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

# SPECPATH 是 spec 文件所在目录，上一层才是仓库根
ROOT = Path(SPECPATH).resolve().parent

# ---- CUDA / cuDNN 原生库 ----
# onnxruntime-gpu 的 CUDA EP 要靠 nvidia/*/bin 下的 DLL，PyInstaller 不会自动收集
binaries = []
_site = Path(sysconfig.get_paths()["purelib"])
_nvidia = _site / "nvidia"
if _nvidia.is_dir():
    for _dll in _nvidia.rglob("*.dll"):
        _rel = _dll.relative_to(_site)          # nvidia/cu13/bin/x86_64/xxx.dll
        binaries.append((str(_dll), str(_rel.parent)))
    print(f"[spec] nvidia DLL 收集: {sum(1 for b in binaries)} 个")

datas = []
# qfluentwidgets 的图标/字体资源是运行时读取的，必须带上
datas += collect_data_files("qfluentwidgets")

# ---- 运行期数据（不是代码，PyInstaller 默认不会带） ----
# RapidOCR 的 .onnx 模型与字典文件在包内，缺了会在 s20 直接崩
datas += collect_data_files("rapidocr_onnxruntime")
datas += collect_data_files("faster_whisper")

# ---- dist-info：importlib.metadata 的数据源 ----
# rapidocr 会用 importlib.metadata.version("rapidocr-onnxruntime") 查版本，
# 冻结后没有 dist-info 就抛 "No package metadata was found"。
_METADATA_PACKAGES = [
    "rapidocr-onnxruntime",
    "onnxruntime",
    "onnxruntime-gpu",
    "faster-whisper",
    "ctranslate2",
    "av",
    "numpy",
    "pillow",
    "httpx",
    "httpcore",
    "fastapi",
    "starlette",
    "uvicorn",
    "websockets",
    "pydantic",
    "pydantic-settings",
    "typer",
    "rich",
    "PyYAML",
    "psutil",
    "fonttools",
    "qfluentwidgets",
    "PySide6",
    "shiboken6",
]
for _pkg in _METADATA_PACKAGES:
    try:
        datas += copy_metadata(_pkg)
    except Exception:      # 未安装的可选依赖跳过
        pass
_assets = ROOT / "src" / "hardsub" / "ui" / "desktop" / "assets"
if _assets.exists():
    datas.append((str(_assets), "hardsub/ui/desktop/assets"))

for name in ("configs/default.yaml", "configs/glossary.yaml"):
    src = ROOT / name
    if src.exists():
        datas.append((str(src), "configs"))

hiddenimports = (
    collect_submodules("uvicorn")          # loops / protocols / lifespan 都是动态导入
    + collect_submodules("hardsub")
    + collect_submodules("yt_dlp")         # v1.2：extractor 大量懒加载（lazy_extractors），不 collect 会 ImportError
    + [
        "websockets",
        "websockets.legacy",
        "websockets.legacy.server",
        "httpx",
        "qfluentwidgets",
    ]
)

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT), str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "pytest", "tests", "torch", "matplotlib", "tkinter",
        "PyQt5", "PyQt6", "IPython", "notebook", "pandas",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="hardsub-studio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 纯 GUI：不弹黑框
    icon=str(ROOT / "packaging" / "logo.ico"),
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="hardsub-studio",
)
