# M3 实测记录：ASR / 时间轴对齐 / 空格恢复

## 1. faster-whisper 标定（交付项⑥）

环境：faster-whisper **1.2.1** + ctranslate2 **4.9.1**，CPU int8，**不需要 torch**。

| 项 | 实测（2.mp4，32.07s） | 目标 | 结论 |
|---|---|---|---|
| 模型 | small / int8 | — | — |
| 耗时 | **7.3 s** | RTF < 0.5（<16s） | ✅ RTF = **0.228** |
| 峰值 RSS | **452 MB** | 可用 3.6 GB 下安全 | ✅ 余量充足 |
| 段数 / 词数 | 6 段 / **160 词** | — | 词级时间戳可用 |
| 模型下载 | 148 s（460 MB） | — | **必须走 hf-mirror** |

### 必须知道的坑：huggingface.co 不可达

```
https://huggingface.co        → 超时
https://hf-mirror.com         → 200
```
`faster-whisper` 默认从官方站点拉模型，在本机直接卡死。处理：
`asr.hf_endpoint: auto` 时在 import 前设置 `HF_ENDPOINT=https://hf-mirror.com`。
`auto` 分支已实现，`official` 会清空该变量供海外环境使用。

### 资源冲突矩阵（交付项⑥）

| 阶段 | 峰值内存 | 耗时（32s 视频） | 是否与其它阶段重叠 |
|---|---|---|---|
| detect（det 复用后） | ~380 MB | 26/96 次 det | 否（串行） |
| OCR | ~450 MB | 14.5 s | 否 |
| **ASR** | **452 MB** | **7.3 s** | 否 |
| align（30fps 能量扫描） | ~300 MB | 5.4 s | 否 |
| mask + inpaint（M5，预估） | 1.5~2.5 GB（含 torch） | 2~5 min | 否 |

结论：`max_concurrency=1` 足够；ASR 与 detect 不冲突（串行执行）。
真正的挤压点在 M5：torch + LaMa 会吃掉 1.5 GB 以上，届时必须保持"阶段间卸载模型"。

## 2. det 复用（交付项②）

策略：连续 `det_reuse_frames=5` 个采样帧复用上一次 det 结果；
在**镜头切点**（来自 s10 shots）或**画面平均亮度突变** `> det_luma_jump=12` 时强制重跑。

2.mp4 实测：**det 调用 26 / 96 帧（复用 73%）**。
副作用是噪声轨迹变少（5 → 3 条），间接把 OCR 调用从 74 降到 60。

### 干净复测（空闲机器，M3 补充）

| 视频 | 时长 | det 调用 | detect 耗时 | 目标 | 结论 |
|---|---|---|---|---|---|
| 1.mp4 | 28.21 s | 18/85（复用 79%） | **8.53 s** | 5~8 s | 略超 |
| 2.mp4 | 32.07 s | 26/96（复用 73%） | **10.86 s** | 5~8 s | 超 |

相对 M2 的 17.87 s，1.mp4 降 **52%**。剩余成本全在 det 本身（130~165 ms × 18~26 次）。

**决定（M3 评审）**：M4 之前不再动 det 参数——
3fps 下 5 帧窗口 = 1.67 s 已是最保守安全值，改 8 帧会漏 0.4 s 级字幕（M1 标定 78.6% 已证明边界）。
等 M4 端到端数据出来：若 det 占比 > 30%，再改 `reuse_frames=8` 并在快节奏样本上重验命中率。

> 295 s 那次是模型下载抢占 CPU 的假数据，已作废。

## 3. 时间轴对齐（交付项④）

对齐后 2.mp4：**19 段，边界来源 `visual` 100%，时间轴问题 0**（倒挂/重叠/空文本全 0）。

M2（外推）→ M3（视觉边界）的收窄示例：

| 片段 | M2 | M3 | 变化 |
|---|---|---|---|
| s0003 | 3.25–5.68 | 3.27–5.15 | end **-0.53 s** |
| s0004 | 5.68–7.15 | 5.55–6.98 | start **-0.13 s** |

### 关于帧量化下限（口径修正）

GT 以帧为单位、预测是浮点秒，`abs(gt_start - pred_start)` 的量化下限约 **0.5 帧**（16 ms）。
**报告里不做"扣除 0.5 帧"的换算**：那会把 0.5 帧误差算成 0，没有意义，也掩盖真实分布。
正确表述是："0.5 帧以内的误差在帧级别上不可区分"，验收标准"中位数 ≤ 2 帧"在该下限下依然合理。
实际数据照原样报。

> **缺口（需你提供素材）**：边界误差中位数/P95 需要**人工标注 SRT** 做 GT。
> 目前只有 OCR 自产片段，用它当 GT 是循环论证，不能当作验收证据。
> 请给 1.mp4 / 2.mp4 的人工 SRT（哪怕只标 10 条），我即可用 `tools/eval_timeline.py` 出数。

## 4. 空格恢复（交付项①）

实现位置：`subs/spacing.py::restore_spacing(text, asr_tokens)`，在 **s60_align** 调用。

规则：
1. CJK ↔ 拉丁/数字 相邻处插空格；
2. ASR 已识别为**单一 token** 的混合词（`iPhone`/`WiFi`/`SFExpress`/`48h`）受保护：
   内部不插空格，且 OCR 若拆成 `i Phone` 会被合回去（长的 token 优先匹配）。

2.mp4 实测：`space_errors 0 → 0`——该片全是纯中文，没有该修的边界，属预期。
规则正确性由 22 条单测覆盖（`test_m3_components.py`）+ `mixed.mp4` 合成样本验证。

> **缺口**：修复前后"空格正确率"需人工抽检 20 条真实素材。2.mp4 无混排，
> 需要一条含中英混排的真实视频（或你确认用 `mixed.mp4` 合成替代）。

## 5. title 排除（交付项③）

- `s60_align` 输入只读 `segments_src.json`（只含 subtitle）；
- 输入侧断言：若发现 `region_type=title` 直接抛 `StageError`；
- 输出侧断言：`assert all(s.region_type != "title" ...)`；
- QC 里记 `n_title_in_output`，当前 = 0。

## 6. 字体加载失败的回退策略（交付项⑤，M6 执行）

`hsr fontcheck` 失败时**不允许静默继续**。M6 烧录逻辑固定为：

```
fontcheck(family, fontsdir)
├─ 成功 → 用 ass_libass 烧录
└─ 失败 → 默认回退 pil_raster（M1 已实现，M6 复用）
          并在 QC 打 flag: font_fallback（warn，不是 error）
          仅当 --strict-font 时抛 FontNotLoadedError 退出（exit 9）
```

理由：静默用 ArialMT 烧英文是用户最难发现、也最难接受的结果；
`pil_raster` 是确定性路径，回退后视觉上只是"字体近似度下降"，不会变成"字形完全错"。
QC 报告里必须显式列出 `font_fallback`，让 review 阶段能看到。
