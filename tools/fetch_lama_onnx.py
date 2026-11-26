"""下载 LaMa ONNX 权重（M5 用，无需 torch）。

优先 ONNX 路线的理由（评审确认）：
- 省掉 ~2.5 GB 的 torch 依赖；
- 与 OCR 共用 onnxruntime，运行时只有一套推理栈；
- 8 GB 显存更宽裕（ONNX 版估 0.8~1.2 GB，torch 版约 1.5 GB）。

用法：
    python tools/fetch_lama_onnx.py                 # 下 lama.onnx（约 200MB）
    python tools/fetch_lama_onnx.py --variant fp32  # 下 lama_fp32.onnx（更大更准）
    python tools/fetch_lama_onnx.py --list          # 只列文件不下载
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hardsub.config import load_config  # noqa: E402
from hardsub.runtime.paths import download_path, prepare_env  # noqa: E402

REPO = "Carve/LaMa-ONNX"
VARIANTS = {"fp16": "lama.onnx", "fp32": "lama_fp32.onnx"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default="fp16", choices=sorted(VARIANTS))
    ap.add_argument("--repo", default=REPO)
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    cfg = load_config(None)
    env = prepare_env(cfg.paths)
    print(f"下载根目录: {env['HSR_DOWNLOAD_DIR']}")
    print(f"HF_HOME   : {env['HF_HOME']}")

    from huggingface_hub import HfApi, hf_hub_download

    api = HfApi(endpoint=os.environ["HF_ENDPOINT"])
    info = api.model_info(args.repo, files_metadata=True)
    files = {s.rfilename: (s.size or 0) for s in (info.siblings or [])}
    print(f"\n{args.repo} 文件清单:")
    for name, size in sorted(files.items()):
        print(f"  {name:32s} {size / 1e6:8.1f} MB")
    if args.list:
        return

    fname = VARIANTS[args.variant]
    if fname not in files:
        raise SystemExit(f"{args.repo} 里没有 {fname}；可用: {sorted(files)}")

    target_dir = download_path("models", "lama")
    print(f"\n下载 {fname} → {target_dir}")
    path = hf_hub_download(
        repo_id=args.repo,
        filename=fname,
        local_dir=str(target_dir),
        endpoint=os.environ["HF_ENDPOINT"],
    )
    p = Path(path)
    print(f"完成: {p}  ({p.stat().st_size / 1e6:.1f} MB)")
    print(f"配置写入 configs/default.yaml: inpaint.onnx_path: {p}")


if __name__ == "__main__":
    main()
