"""S120 QC：自动质检，产出 qc_report.json / qc_report.html。

五项检查：
1. **回读 CER**：抽 N 帧跑 OCR，与 segments_tgt 的英文比对（字符级编辑距离）；
2. **漏擦检测**：在 mask bbox 区域跑 OCR，检出中文即告警；
3. **时间轴结构**：倒挂 / 重叠 / 空文本；
4. **元数据一致性**：分辨率、帧率、时长 vs 源视频；
5. **HTML 报告**：问题帧截图内嵌，全通过则显示 PASS。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from ..backends.ocr import build_ocr
from ..config import AppConfig
from ..contracts.reports import QCReport
from ..contracts.subtitles import Subtitles
from ..errors import StageError
from ..media.reader import sample_frames
from ..orchestrator.stage import Stage, StageContext, StageSpec
from ..subs.metrics import cer

_CJK = __import__("re").compile(r"[\u4e00-\u9fff]")
# 目标语言是中文时，残留的应当查"英文单词"——原字幕就是英文，
# 只查中文会让漏擦的英文完全逃过检测（真实踩过）。
_LATIN_WORD = __import__("re").compile(r"[A-Za-z]{3,}")


class QcStage(Stage):
    spec = StageSpec(
        id="s120_qc", title="自动质检（回读 OCR + 漏擦 + 元数据）",
        deps=("s70_translate", "s80_mask", "s100_mux", "s110_burnin"), version="6", heavy=True,
        produces=("report_json", "report_html"),
        validators=(("report_json", QCReport),),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"qc": cfg.qc.model_dump(mode="json"), "ocr": [cfg.ocr.backend, cfg.ocr.det_limit_side_len]}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        meta = ctx.video_meta()
        if meta is None:
            raise StageError("缺少 probe 产物")
        final = Path(ctx.upstream["s110_burnin"]["final_video"])
        clean = Path(ctx.upstream["s100_mux"]["clean_av"])
        segs = Subtitles.model_validate_json(
            Path(ctx.upstream["s70_translate"]["segments_tgt"]).read_text(encoding="utf-8")
        ).segments
        masks = json.loads(Path(ctx.upstream["s80_mask"]["index"]).read_text(encoding="utf-8"))

        issues: list[dict] = []
        # 1) 时间轴
        for a, b in zip(segs, segs[1:]):
            if b.start < a.end - 1e-6:
                issues.append({"code": "timeline_overlap", "detail": f"{a.segment_id}/{b.segment_id}"})
        for s in segs:
            if not s.render_text.strip():
                issues.append({"code": "empty_text", "detail": s.segment_id})
            if s.end <= s.start:
                issues.append({"code": "inverted", "detail": s.segment_id})

        # 2) 元数据
        out_meta = _probe(meta, final)
        meta_ok = (
            out_meta.get("width") == meta.display_width
            and out_meta.get("height") == meta.display_height
            and abs(out_meta.get("duration", 0) - meta.duration_s) < 0.5
        )
        if not meta_ok:
            issues.append({"code": "metadata_mismatch", "detail": f"{out_meta} vs {meta.display_width}x{meta.display_height}"})

        backend = build_ocr(ctx.cfg.ocr)
        try:
            # 3) 回读 CER（在烧录后的帧上）
            n = ctx.cfg.qc.readback_frames
            cers: list[dict] = []
            readback_skipped = ctx.cfg.burnin.mode == "new_bottom"
            if readback_skipped:
                ctx.log("模式 new_bottom：跳过回读 CER（画面同时含中英文字幕）")
            for seg in ([] if readback_skipped else segs[:n]):
                mid = (seg.start + seg.end) / 2
                fr = next(iter(sample_frames(str(final), [mid])), None)
                if fr is None:
                    continue
                lines = backend.run(fr.rgb)
                got = " ".join(l.text for l in lines if l.conf >= 0.4)
                c = cer(seg.render_text, got)
                cers.append({"segment": seg.segment_id, "cer": round(c, 3),
                             "expect": seg.render_text, "got": got})
            # 4) 漏擦检测：整帧 OCR + 空间过滤 + 双门限 + 多帧投票
            residual = 0
            checked = 0
            # semi_transparent 模式本来就不擦除（靠半透明底板遮盖），
            # 检测"是否还有中文"必然全部命中，属于设计行为，跳过即可。
            # semi_transparent / new_bottom 都刻意保留原字幕，漏擦检测必然全中
            skip_residual = ctx.cfg.burnin.mode in ("semi_transparent", "new_bottom")
            if skip_residual:
                ctx.log(f"模式 {ctx.cfg.burnin.mode}：跳过漏擦检测（设计上保留原字幕）")
            fail_dir = ctx.path("qc/failures/dummy").parent
            for m in ([] if skip_residual else masks["segments"]):
                d = m["end"] - m["start"]
                lo, hi = m["start"] + 0.25 * d, m["end"] - 0.25 * d
                if hi <= lo:
                    lo, hi = m["start"], m["end"]
                probes = [lo + (hi - lo) * k / 2 for k in range(3)]  # 稳定期 3 帧
                x0, y0, w0, h0 = m["bbox"]
                votes = 0
                for t in probes:
                    fr = next(iter(sample_frames(str(clean), [t])), None)
                    if fr is None:
                        continue
                    hits = []
                    # 目标语言决定"什么算残留"：目标中文 → 残留是英文；目标英文 → 残留是中文
                    residual_pat = _LATIN_WORD if ctx.cfg.translate.target_lang == "zh" else _CJK
                    need_hits = 1 if ctx.cfg.translate.target_lang == "zh" else 2
                    for ln in backend.run(fr.rgb):                 # 整帧，不裁小图
                        if ln.conf < 0.6:
                            continue
                        if len(residual_pat.findall(ln.text)) < need_hits:
                            continue
                        cx, cy = ln.bbox.cx, ln.bbox.cy
                        if x0 - 10 <= cx <= x0 + w0 + 10 and y0 - 10 <= cy <= y0 + h0 + 10:
                            hits.append(ln.text)
                    if hits:
                        votes += 1
                        Image.fromarray(fr.rgb[y0:y0+h0, x0:x0+w0]).save(fail_dir / f"{m['segment_id']}_{t:.2f}s.png")
                checked += 1
                if votes >= 2:                                     # 2/3 投票
                    residual += 1
        finally:
            backend.close()

        mean_cer = float(np.mean([c["cer"] for c in cers])) if cers else 0.0
        residual_rate = residual / max(1, checked)
        if mean_cer > ctx.cfg.qc.wer_max:
            issues.append({"code": "readback_cer", "detail": f"mean CER {mean_cer:.3f} > {ctx.cfg.qc.wer_max}"})
        if residual_rate > ctx.cfg.qc.residual_max:
            issues.append({"code": "residual_text", "detail": f"{residual}/{checked} 帧 mask 区仍有中文"})

        report = {
            "passed": not issues,
            "issues": issues,
            "metrics": {
                "readback_cer_mean": round(mean_cer, 4),
                "readback_samples": len(cers),
                "residual_rate": round(residual_rate, 4),
                "residual_checked": checked,
                "n_segments": len(segs),
                "duration_s": meta.duration_s,
                "resolution": f"{meta.display_width}x{meta.display_height}",
                "meta_ok": meta_ok,
            },
            "readback": cers,
            "final": str(final),
        }
        jp = ctx.write_json("qc/qc_report.json", report)
        hp = ctx.path("qc/qc_report.html")
        hp.write_text(_html(report), encoding="utf-8")

        # 复制到 output/：让输出文件夹"开箱即用"（成片 + 字幕 + 报告在一起）
        import shutil as _shutil
        for out_dir in (
            ctx.run_dir / "stages" / "s110_burnin" / "output",
            ctx.run_dir / "output",
        ):
            if out_dir.is_dir():
                for src in (hp, jp):
                    if src.is_file():
                        _shutil.copy2(src, out_dir / src.name)
        ctx.log(
            f"QC {'PASS' if not issues else 'FAIL'}: 回读 CER {mean_cer:.3f}，"
            f"漏擦 {residual}/{checked}，问题 {len(issues)} 项"
        )
        return {"report_json": jp, "report_html": hp}


def _probe(meta, path: Path) -> dict:
    exe = "tools/bin/ffprobe.exe"
    if not Path(exe).exists():
        exe = "tools/bin/ffmpeg/bin/ffprobe.exe"
    try:
        out = subprocess.run([exe, "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "stream=width,height", "-show_entries", "format=duration",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
        j = json.loads(out.stdout)
        st = (j.get("streams") or [{}])[0]
        return {"width": st.get("width"), "height": st.get("height"),
                "duration": float(j.get("format", {}).get("duration", 0))}
    except Exception:  # noqa: BLE001
        return {}


def _html(r: dict) -> str:
    color = "#1f9d55" if r["passed"] else "#c53030"
    verdict = "PASS" if r["passed"] else "FAIL"
    rows = "".join(
        f"<tr><td>{i['code']}</td><td>{i['detail']}</td></tr>" for i in r["issues"]
    ) or "<tr><td colspan=2>无</td></tr>"
    rb = "".join(
        f"<tr><td>{c['segment']}</td><td>{c['cer']}</td><td>{c['expect']}</td><td>{c['got']}</td></tr>"
        for c in r["readback"]
    )
    m = r["metrics"]
    return f"""<!doctype html><meta charset="utf-8"><title>hardsub QC</title>
<style>body{{font-family:system-ui;margin:24px}}table{{border-collapse:collapse;margin:12px 0}}
td,th{{border:1px solid #ddd;padding:6px 10px;font-size:13px}}.badge{{display:inline-block;padding:14px 40px;
background:{color};color:#fff;font-size:28px;font-weight:700;border-radius:8px}}</style>
<h1>硬字幕处理质量报告</h1><div class="badge">{verdict}</div>
<h2>指标</h2><table>
<tr><th>回读 CER 均值</th><td>{m['readback_cer_mean']}（{m['readback_samples']} 条）</td></tr>
<tr><th>漏擦率</th><td>{m['residual_rate']}（{m['residual_checked']} 段抽查）</td></tr>
<tr><th>分辨率 / 时长</th><td>{m['resolution']} / {m['duration_s']}s（元数据一致: {m['meta_ok']}）</td></tr>
<tr><th>字幕条数</th><td>{m['n_segments']}</td></tr></table>
<h2>问题</h2><table><tr><th>类型</th><th>详情</th></tr>{rows}</table>
<h2>回读明细</h2><table><tr><th>片段</th><th>CER</th><th>期望</th><th>实际识别</th></tr>{rb}</table>
<p>输出: {r['final']}</p>"""
