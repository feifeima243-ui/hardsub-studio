"""CUDA / cuDNN 的 DLL 预加载。

为什么需要单独一层：

- **开发环境**能跑，是因为 ``site-packages/nvidia/*/bin`` 恰好被 ONNX Runtime 找到；
- **冻结成 exe 后**，这些 DLL 不在 exe 目录、也不在任何默认搜索路径上，
  ``CUDAExecutionProvider`` 创建失败，s90 直接报"拒绝降级"；
- Windows 上 ``os.add_dll_directory()`` 的生效范围是**当前进程**，所以必须在
  创建 ORT session 之前调用。

三层防御：
1. 打包层把 ``nvidia/**/*.dll`` 原样带进 ``_internal/nvidia/...``（见 spec）；
2. 运行时把找到的每个目录加入 DLL 搜索路径（本模块）；
3. 兜底再把 ``onnxruntime/capi`` 加进去（某些构建会把 cublas/cudnn 副本放这里）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_LOADED = False
_added: list[str] = []


def _candidate_roots() -> list[Path]:
    roots: list[Path] = []

    # 1) 冻结环境：PyInstaller 把 datas/binaries 放在 _MEIPASS（onedir 下就是 _internal）
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass) / "nvidia")
        roots.append(Path(meipass))

    # 2) 开发环境：site-packages/nvidia
    for entry in sys.path:
        p = Path(entry or ".")
        if p.name in ("site-packages", "dist-packages"):
            roots.append(p / "nvidia")

    # 3) exe/仓库旁边（用户手动放 DLL 的兜底位置）
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent / "nvidia")
        roots.append(Path(sys.executable).resolve().parent)

    seen: set[Path] = set()
    unique: list[Path] = []
    for r in roots:
        try:
            rr = r.resolve()
        except OSError:
            continue
        if rr in seen or not rr.is_dir():
            continue
        seen.add(rr)
        unique.append(rr)
    return unique


def _add_dir(path: Path) -> None:
    if os.name != "nt":
        return
    key = str(path)
    if key in _added:
        return
    try:
        os.add_dll_directory(key)
        _added.append(key)
    except (OSError, AttributeError):
        pass


# 依赖顺序：被依赖的先加载（cublas → cublasLt，cudnn64_9 → 其余 cudnn_*）
_PRIORITY = (
    "cublas64_13.dll",
    "cublasLt64_13.dll",
    "nvrtc-builtins64_135.dll",
    "nvrtc64_130_0.dll",
    "nvblas64_13.dll",
    "cudnn64_9.dll",
    "cudnn_graph64_9.dll",
    "cudnn_ops64_9.dll",
    "cudnn_cnn64_9.dll",
    "cudnn_adv64_9.dll",
    "cudnn_heuristic64_9.dll",
    "cudnn_ext64_9.dll",
    "cudnn_engines_precompiled64_9.dll",
    "cudnn_engines_runtime_compiled64_9.dll",
    "cudnn_engines_tensor_ir64_9.dll",
)


def _load_by_path(path: Path) -> bool:
    """显式按完整路径加载 DLL。

    只做 add_dll_directory 是不够的：onnxruntime 加载 providers_cuda.dll 时
    走的是 LOAD_WITH_ALTERED_SEARCH_PATH，**不理会** AddDllDirectory 注册的目录，
    于是它找不到 cublasLt64_13.dll。先把依赖逐个 LoadLibrary 进进程，
    Windows 解析依赖时会优先命中"已加载模块"。
    """
    if os.name != "nt":
        return False
    import ctypes

    try:
        ctypes.WinDLL(str(path))
        return True
    except OSError:
        return False


def _explicit_load(roots: list[Path]) -> int:
    found: dict[str, Path] = {}
    for root in roots:
        try:
            for dll in root.rglob("*.dll"):
                found.setdefault(dll.name.lower(), dll)
        except OSError:
            continue

    loaded = 0
    for name in _PRIORITY:
        p = found.pop(name.lower(), None)
        if p is not None and _load_by_path(p):
            loaded += 1
    for name in sorted(found):          # 其余按名称顺序
        if _load_by_path(found[name]):
            loaded += 1
    return loaded


def preload_nvidia_dlls(force: bool = False) -> list[str]:
    """把 nvidia DLL 所在目录加入搜索路径；返回实际加入的目录列表。

    幂等：重复调用只会在第一次真正生效。
    """
    global _LOADED
    if _LOADED and not force:
        return list(_added)

    for root in _candidate_roots():
        # nvidia/<pkg>/bin[/x86_64] 这类结构：把每个含 dll 的目录都加进去
        has_dll = False
        try:
            has_dll = any(root.rglob("*.dll"))
        except OSError:
            has_dll = False
        if has_dll:
            for sub in root.rglob("*"):
                if sub.is_dir() and any(sub.glob("*.dll")):
                    _add_dir(sub)
            _add_dir(root)

    # 兜底：onnxruntime 自带的 capi 目录
    try:
        import onnxruntime

        _add_dir(Path(onnxruntime.__file__).resolve().parent / "capi")
    except Exception:  # noqa: BLE001
        pass

    n = _explicit_load(_candidate_roots())
    if n:
        _added.append(f"explicit-load:{n}")

    _LOADED = True
    return list(_added)


def describe() -> str:
    dirs = preload_nvidia_dlls()
    if not dirs:
        return "未找到 nvidia DLL 目录（GPU 擦除不可用）"
    return f"已加入 {len(dirs)} 个 DLL 目录: " + "; ".join(dirs[:3]) + (" …" if len(dirs) > 3 else "")
