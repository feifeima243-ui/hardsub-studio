"""Review UI v1：只看不改。

按评审决定，M2 的 UI 只做「浏览 + 勾选 flag」：
- Gradio 的表格编辑器处理长文本体验很差，复杂编辑留到 M7 或按需再补；
- title 轨迹默认折叠（``review.show_title_by_default: false``），并在列表里单独标注；
- 勾选结果写回 ``segments_src.json`` 的 ``flags``（`user_excluded`），不破坏原始数据。

运行：``hsr review --run-dir runs/xxx``
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ..config import AppConfig
from ..contracts.regions import RegionIndex
from ..contracts.subtitles import BBox, Subtitles

COLUMNS = ["id", "开始", "结束", "区域", "类型", "文本", "置信度", "标记", "排除"]


def _load(run_dir: Path) -> tuple[Subtitles, list[dict], RegionIndex | None]:
    base = run_dir / "stages" / "s40_segment" / "segments"
    src = Subtitles.model_validate_json((base / "segments_src.json").read_text(encoding="utf-8"))
    titles: list[dict] = []
    tp = base / "segments_title.json"
    if tp.exists():
        titles = json.loads(tp.read_text(encoding="utf-8"))
    regions = None
    rp = run_dir / "stages" / "s20_detect" / "regions.json"
    if rp.exists():
        regions = RegionIndex.model_validate_json(rp.read_text(encoding="utf-8"))
    return src, titles, regions


def _rows(subs: Subtitles, titles: list[dict], show_titles: bool) -> list[list]:
    rows = []
    for s in subs.segments:
        rows.append(
            [
                s.segment_id,
                f"{s.start:.2f}",
                f"{s.end:.2f}",
                s.track_id,
                s.region_type,
                s.render_text.replace("\n", " / "),
                f"{s.confidence:.2f}",
                ",".join(s.flags) or "-",
                "user_excluded" in s.flags,
            ]
        )
    if show_titles:
        for t in titles:
            rows.append(
                [
                    t["segment_id"],
                    f"{t['start']:.2f}",
                    f"{t['end']:.2f}",
                    t["track_id"],
                    "title",
                    t["source_text"].replace("\n", " / "),
                    f"{t['confidence']:.2f}",
                    ",".join(t.get("flags") or []) or "-",
                    True,
                ]
            )
    return rows


def _preview(run_dir: Path, seg_id: str, subs: Subtitles, titles: list[dict]) -> np.ndarray | None:
    from ..media.reader import sample_frames

    target = next((s for s in subs.segments if s.segment_id == seg_id), None)
    bbox: BBox | None = None
    t = 0.0
    if target is not None:
        bbox, t = target.bbox, (target.start + target.end) / 2
    else:
        for td in titles:
            if td["segment_id"] == seg_id:
                bbox = BBox(**{k: td["bbox"][k] for k in ("x", "y", "w", "h")})
                t = (td["start"] + td["end"]) / 2
                break
    if bbox is None:
        return None

    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    video = man["input_path"]
    for fr in sample_frames(video, [t]):
        img = fr.rgb.copy()
        pad = 12
        x0, y0 = max(0, bbox.x - pad), max(0, bbox.y - pad)
        x1 = min(img.shape[1], bbox.x2 + pad)
        y1 = min(img.shape[0], bbox.y2 + pad)
        img[max(0, y0 - 2) : y0, x0:x1] = (255, 40, 40)
        img[max(0, y1 - 2) : y1, x0:x1] = (255, 40, 40)
        img[y0:y1, max(0, x0 - 2) : x0] = (255, 40, 40)
        img[y0:y1, max(0, x1 - 2) : x1] = (255, 40, 40)
        return img
    return None


def build_ui(run_dir: str | Path, cfg: AppConfig):  # pragma: no cover - 需要 gradio
    """构建 Blocks（不启动）。单独拆出来，便于在测试里验证能否构造成功。"""
    try:
        import gradio as gr
    except ImportError as exc:
        raise SystemExit("需要 gradio：.\\.venv\\Scripts\\python.exe -m pip install gradio") from exc

    run_dir = Path(run_dir)
    subs, titles, regions = _load(run_dir)
    show_titles = cfg.review.show_title_by_default

    header = f"run: {run_dir.name} · 字幕 {len(subs.segments)} 条 · 标题 {len(titles)} 条"
    if regions is not None:
        header += f" · 轨迹 {len(regions.tracks)} 条"

    def refresh(show_t: bool):
        return _rows(subs, titles, show_t)

    def on_select(evt: gr.SelectData):
        try:
            sid = rows.value[evt.index[0]][0]
        except Exception:
            return None
        return _preview(run_dir, sid, subs, titles)

    with gr.Blocks(title="hardsub review") as demo:
        gr.Markdown(f"### {header}\n只看不改：勾选“排除”后点保存，写入 `flags=user_excluded`。title 轨迹默认折叠，不参与翻译/烧录。")
        with gr.Row():
            show_t = gr.Checkbox(value=show_titles, label="显示 title 轨迹")
        rows = gr.Dataframe(
            headers=COLUMNS,
            value=_rows(subs, titles, show_titles),
            interactive=True,
            wrap=True,
            label="片段",
        )
        img = gr.Image(label="选中片段所在帧（红框=bbox）", height=480)
        with gr.Row():
            save = gr.Button("保存勾选结果", variant="primary")
            msg = gr.Markdown("")

        rows.select(on_select, None, img)
        show_t.change(refresh, show_t, rows)

        def do_save(table: list[list]):
            data = json.loads((run_dir / "stages" / "s40_segment" / "segments" / "segments_src.json").read_text(encoding="utf-8"))
            excluded = {r[0] for r in table if len(r) >= 9 and str(r[8]).lower() in ("true", "1") and str(r[4]) != "title"}
            n = 0
            for seg in data["segments"]:
                flags = [f for f in seg.get("flags", []) if f != "user_excluded"]
                if seg["segment_id"] in excluded:
                    flags.append("user_excluded")
                    n += 1
                seg["flags"] = flags
            out = Subtitles.model_validate(data)
            (run_dir / "stages" / "s40_segment" / "segments" / "segments_src.json").write_text(
                out.model_dump_json(indent=2), encoding="utf-8"
            )
            return f"已保存：{n} 条标记为排除。"

        save.click(do_save, rows, msg)

    return demo


def launch(run_dir: str | Path, cfg: AppConfig) -> None:  # pragma: no cover - 需要交互环境
    demo = build_ui(run_dir, cfg)
    demo.launch(server_name=cfg.ui.host, server_port=cfg.ui.port, share=False, inbrowser=True)
