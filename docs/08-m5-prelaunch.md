# M5 预研：擦除模块（LaMa）与显存冲突

> 状态：预研完成，代码未落地。等 M4 验收通过后开工。

---

## 1. 依赖与来源

| 组件 | 选择 | 许可 | 获取方式与实测 |
|---|---|---|---|
| 运行时 | **PyTorch cu128** | BSD-3 | `download.pytorch.org/whl/cu128` **可达（200, 2.6s）**，约 2.5 GB |
| 擦除模型 | **LaMa**（big-lama） | Apache-2.0 | 优先 `simple-lama-inpainting`（PyPI 可达）；权重走 HF，需 hf-mirror |
| 备选（时序） | STTN | MIT | 权重在 Google Drive，**本机取不到**，暂缓 |
| 不选的 | ProPainter | **S-Lab 非商用** | 权重在 GitHub release（本机不可达）且 8 GB 卡放不下 |

**RTX 5070 Laptop 是 Blackwell(sm_120)**：必须 cu128 轮子，否则报
`no kernel image is available for execution on the device`。这是硬约束，不是优化项。

`requirements/gpu.in` 已写好：

```
--extra-index-url https://download.pytorch.org/whl/cu128
torch>=2.7
```

## 2. 显存预算表（8 GB 卡）

| 阶段 | 模型 | 常驻显存 | 说明 |
|---|---|---|---|
| s20/s30 | RapidOCR（ONNX） | **0** | CPUExecutionProvider，不占显存 |
| s50 | faster-whisper（CTranslate2） | **0** | CPU int8 |
| **s70** | **Ollama qwen2.5:3b** | **~2.4 GB** | Q4 |
| s70 | Ollama qwen2.5:7b | ~5.2 GB | Q4，能跑但没余量给别的 |
| **s90** | **LaMa（torch）** | **~1.5 GB** | 512 分块 |
| s90 | STTN | ~2.5 GB | 备选 |
| s90 | ProPainter | ~6.2 GB | 基本不可用 |

**唯一真正会撞的组合：Ollama(3B, 2.4G) + LaMa(1.5G) = 3.9 GB** —— 单看数字不撞，
但 Ollama 默认 `keep_alive=5m`，跑完翻译**不会立刻释放**，加上 CUDA context 碎片、
Windows 桌面合成占用（1~1.5 GB），8 GB 卡上叠加就可能 OOM。
7B 的情况（5.2 + 1.5 = 6.7 GB）几乎必炸。

## 3. 已落地的机制

### 3.1 阶段结束显式卸载 Ollama

`OllamaBackend.close()` 会打一发 `keep_alive: 0` 的空请求（`runtime/resource.py::ollama_release`），
让模型立刻退出显存。**这一步是自动的**，跑完 s70 就执行，不依赖用户记得手动卸。

### 3.2 显存记账 + LRU 驱逐

`runtime/resource.py::ResourceBroker`：

- 注册每个模型的估算显存与卸载回调；
- `acquire(name)` 若超预算，按 **LRU 卸载**其它已加载模型，而不是等 OOM；
- `release_all()` 在阶段边界调用；
- `snapshot()` 输出 `{budget_mb, used_mb, loaded}`，写进阶段日志便于事后归因。

10 条单测覆盖：预算内加载、LRU 驱逐、单个模型超预算、重复 release、卸载异常不传播。

### 3.3 子进程隔离（M5 实施）

torch 的 CUDA context **进程退出才彻底释放**，同进程 `del model` 经常归还不了。
所以 M5 的擦除 worker 必须独立进程：

```
父进程（编排）                    子进程（torch worker）
  ├─ 读 mask/frames  ──管道──▶    加载 LaMa（cu128）
  │                               逐块擦除
  └─ 写 clean.mp4    ◀──管道──     处理完 → 退出 → CUDA context 随之销毁
```

- 用 `multiprocessing.get_context("spawn")`（不是 fork，Windows 也只有 spawn）；
- 每个 chunk 传 `(frames_bytes, masks_bytes)`，避免大对象 pickle；
- 父进程在 worker 退出后 **再** 调用 `ResourceBroker.release("inpaint:lama")` 做二次确认。

## 4. 阶段执行的推荐顺序（M5/M6）

```
s20/s30 OCR(CPU) → s50 ASR(CPU) → s70 翻译(Ollama) → **[卸载 Ollama]**
   → s80 mask(CPU) → s90 inpaint(torch 子进程) → [worker 退出]
   → s100 mux(ffmpeg) → s110 burn(ffmpeg/PIL) → s120 qc
```

关键点：**把 Ollama 和 LaMa 放在时间轴的两端**，中间隔着 mask 阶段（纯 CPU），
天然避免了显存重叠；并且 s70 结束时强制卸载。

## 5. 困难样本梯度（M5 ablative 用）

| 样本 | 难度 | 用途 |
|---|---|---|
| `basic.mp4`（合成 flat） | 低 | 冒烟：确认不崩、mask 正确 |
| `photo.mp4`（合成 fBm，`--texture/--highlight/--motion`） | 中 | 参数扫描：纹理复杂度 / 高光强度 / 运动幅度 |
| 1.mp4 | 中 | 真实：米色背景、字幕区缓慢移动 |
| 2.mp4 | 高 | 真实：金属高光 + 细密结构 + 手部运动 |

只有 2.mp4 一条容易过拟合，所以 `photo` 变体的三个参数是必须跑的轴。

## 6. 未决问题（M5 开工时验证）

1. `simple-lama-inpainting` 的权重实际从哪个 HF 仓库拉？本机 `hf-mirror` 对 `advimman/lama`
   的 API 返回 404，需实测确认或用 `model.bin` 直链。
2. LaMa 在 512 分块下的真实显存与吞吐（预估 1.5 GB / 10~20 fps），需标定后回填上表。
3. 擦除后的闪烁指标（`qc.flicker_max`）还没有基线，M5 先测 `basic/photo` 再定阈值。
4. `onnxruntime-gpu` 与 torch 的 CUDA 运行时不共用，若 M7 想给 OCR 上 GPU，
   必须放在**独立子进程**里跑，否则 CUDA 库版本冲突会直接崩。
