"""日志 → 结构化进度（P1.3）。

两层进度：
1. **阶段内**：由各阶段输出的 ``PROGRESS: n/N`` 行给出；
2. **全局**：按**实测耗时的静态权重表**加权。

为什么不用均分 13 个阶段：擦除（~120s）和 translate（~30s）远大于 segment（0.03s），
均分会让进度条前 90% 瞬间跑完、然后卡在最后 10% 几分钟——用户会以为程序死了。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 2.mp4 实测耗时（秒）。改这里等于改"用户看到的进度节奏"。
STAGE_SECONDS: dict[str, float] = {
    "s00_probe": 0.04,
    "s10_extract": 1.5,
    "s20_detect": 10.6,
    "s30_ocr": 14.3,
    "s40_segment": 0.03,
    "s50_asr": 5.8,
    "s60_align": 8.5,
    "s70_translate": 30.0,
    "s80_mask": 3.4,
    "s90_inpaint": 119.6,
    "s100_mux": 0.1,
    "s110_burnin": 6.6,
    "s120_qc": 28.7,
}

_TOTAL_S = sum(STAGE_SECONDS.values())
WEIGHTS: dict[str, float] = {k: v / _TOTAL_S for k, v in STAGE_SECONDS.items()}
STAGE_ORDER: list[str] = list(STAGE_SECONDS)

STAGE_START = re.compile(r"^\[(s\d{2,3}_[a-z0-9_]+)\]\s*执行:\s*(.*)$")
STAGE_CACHED = re.compile(r"^\[(s\d{2,3}_[a-z0-9_]+)\]\s*缓存命中")
STAGE_FAILED = re.compile(r"^\[(s\d{2,3}_[a-z0-9_]+)\].*(失败|错误)")
PROGRESS_LINE = re.compile(r"^PROGRESS:\s*(\d+)\s*/\s*(\d+)\s*$")
LOG_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}\s+\w+\s+")
STAGE_TITLE = {
    "s00_probe": "探测媒体信息",
    "s10_extract": "抽取音轨/帧轴/镜头",
    "s20_detect": "候选区域检测",
    "s30_ocr": "OCR 识别",
    "s40_segment": "跨帧去重与片段合并",
    "s50_asr": "语音识别",
    "s60_align": "时间轴对齐",
    "s70_translate": "翻译",
    "s80_mask": "生成擦除掩膜",
    "s90_inpaint": "擦除硬字幕",
    "s100_mux": "合流",
    "s110_burnin": "烧录字幕",
    "s120_qc": "自动质检",
}


def strip_log_prefix(line: str) -> str:
    """去掉 logging 的 ``2026-11-25 22:21:52,894 INFO    `` 前缀。"""
    return LOG_PREFIX.sub("", line, count=1).strip()


def global_pct(done: set[str], current: str | None, stage_pct: float) -> float:
    """已完成阶段的权重和 + 当前阶段权重 × 阶段内百分比。"""
    base = sum(WEIGHTS.get(s, 0.0) for s in done)
    if current and current in WEIGHTS:
        base += WEIGHTS[current] * max(0.0, min(1.0, stage_pct))
    return round(min(1.0, base), 4)


@dataclass
class JobProgress:
    job_id: str
    current: str | None = None
    title: str | None = None
    stage_pct: float = 0.0
    done: set[str] = field(default_factory=set)

    def snapshot(self) -> dict:
        return {
            "job_id": self.job_id,
            "stage": self.current,
            "title": self.title,
            "stage_pct": round(self.stage_pct, 3),
            "global_pct": global_pct(self.done, self.current, self.stage_pct),
            "stages_done": len(self.done),
            "stages_total": len(STAGE_ORDER),
        }


class ProgressTracker:
    """把 JobManager 的原始事件翻译成前端可直接渲染的消息。"""

    def __init__(self) -> None:
        self._jobs: dict[str, JobProgress] = {}

    def state_of(self, job_id: str) -> JobProgress:
        return self._jobs.setdefault(job_id, JobProgress(job_id=job_id))

    def feed(self, job, event: str) -> list[dict]:
        """``event`` 形如 ``log:<line>`` / ``running`` / ``done`` / ``queued`` / ``cancelled``。"""
        st = self.state_of(job.job_id)
        out: list[dict] = []

        if event.startswith("log:"):
            line = strip_log_prefix(event[4:])
            msg = self._feed_log(job, st, line)
            if msg:
                out.append(msg)
            out.append({"type": "log", "job_id": job.job_id, "stage": st.current, "line": line})
            return out

        if event == "running":
            out.append(self._job_msg(job, st, "running"))
        elif event in ("done", "failed", "cancelled"):
            if event == "done":
                st.done.update(STAGE_ORDER)
            out.append(self._job_msg(job, st, event))
        elif event == "queued":
            out.append(self._job_msg(job, st, "queued"))
        return out

    def _feed_log(self, job, st: JobProgress, line: str) -> dict | None:
        m = STAGE_START.match(line)
        if m:
            sid, title = m.group(1), m.group(2).strip()
            if st.current and st.current != sid:
                st.done.add(st.current)
            st.current, st.title, st.stage_pct = sid, title or STAGE_TITLE.get(sid, ""), 0.0
            return {"type": "stage", "job_id": job.job_id, "stage": sid,
                    "title": st.title, "state": "running", **st.snapshot()}

        m = STAGE_CACHED.match(line)
        if m:
            sid = m.group(1)
            st.done.add(sid)
            return {"type": "stage", "job_id": job.job_id, "stage": sid,
                    "title": STAGE_TITLE.get(sid, ""), "state": "skipped", **st.snapshot()}

        m = PROGRESS_LINE.match(line)
        if m and st.current:
            done, total = int(m.group(1)), max(1, int(m.group(2)))
            st.stage_pct = min(1.0, done / total)
            return {"type": "progress", "job_id": job.job_id, "stage": st.current,
                    "stage_pct": round(st.stage_pct, 3),
                    "global_pct": st.snapshot()["global_pct"]}
        return None

    def _job_msg(self, job, st: JobProgress, state: str) -> dict:
        return {
            "type": "job",
            "job_id": job.job_id,
            "state": state,
            "video": job.video_name,
            "run_dir": str(job.run_dir),
            "elapsed_s": job.elapsed(),
            "error": job.error,
            **st.snapshot(),
        }
