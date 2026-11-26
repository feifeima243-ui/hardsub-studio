"""演示流水线：M0 用来证明 Stage 框架 + 内容哈希缓存确实工作。

不碰 ffmpeg、不碰模型，纯 CPU、毫秒级，可放心跑在 CI 里。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import AppConfig
from ..orchestrator.stage import Stage, StageContext, StageSpec


class DemoInputStage(Stage):
    spec = StageSpec(id="d00_input", title="生成测试片段", produces=("items",))

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"n": cfg.qc.readback_frames, "lang": cfg.translate.source_lang}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        n = min(max(ctx.cfg.qc.readback_frames, 1), 20)
        items = [
            {
                "segment_id": f"s{i:04d}",
                "start": round(i * 1.5, 3),
                "end": round(i * 1.5 + 1.2, 3),
                "source_text": f"第{i + 1}条字幕：价格 {i * 10} 元",
            }
            for i in range(n)
        ]
        p = ctx.path("items.json")
        p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        ctx.log(f"生成 {n} 条")
        return {"items": p}


class DemoEnrichStage(Stage):
    spec = StageSpec(
        id="d10_enrich",
        title="补字符数（模拟翻译）",
        deps=("d00_input",),
        produces=("items_enriched",),
    )

    def config_slice(self, cfg: AppConfig) -> dict:
        return {"target": cfg.translate.target_lang}

    def run(self, ctx: StageContext) -> dict[str, Path]:
        items = ctx.read_upstream_json("d00_input", "items")
        for it in items:
            it["char_count"] = len(it["source_text"])
            it["translated_text"] = f"[{ctx.cfg.translate.target_lang}] len={it['char_count']}"
        p = ctx.path("items_enriched.json")
        p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        ctx.log(f"补齐 {len(items)} 条")
        return {"items_enriched": p}


class DemoReportStage(Stage):
    spec = StageSpec(
        id="d20_report",
        title="汇总报告",
        deps=("d10_enrich",),
        produces=("report",),
    )

    def run(self, ctx: StageContext) -> dict[str, Path]:
        items = ctx.read_upstream_json("d10_enrich", "items_enriched")
        total = sum(i["char_count"] for i in items)
        lines = [
            "# demo 报告",
            "",
            f"- 条目数: {len(items)}",
            f"- 总字符: {total}",
            f"- 首条: {items[0]['translated_text'] if items else 'n/a'}",
        ]
        p = ctx.path("report.md")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ctx.log("报告已生成")
        return {"report": p}
