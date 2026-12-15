# 已知问题与工程教训

> 版本：v0.1.0 · 本文同时记录**未解决的缺陷**和**六轮排雷得到的教训**。
> 教训比缺陷更重要——它们描述的是"下次不要怎么想"。

---

## 一、已知缺陷（未修复）

### 1. 少数段落擦除不彻底（4/19）

- **现象**：2.mp4 全片 19 条字幕，15 条擦除干净，4 条仍有残留中文。
- **已排除**：mask 坐标错位、帧号不同步、mask 尺寸不足、LaMa 未生效。
- **剩余原因**：这 4 段的 `seg.bbox` 位置本身有偏移（疑似 M3 边界误差在该段偏大，
  或该段属于"逐字出现"的动效字幕，静态 bbox 无法覆盖全过程）。
- **当前缓解**：mask 采用**绝对像素覆盖**（上下各 1.2×字高、左右 0.6×字高），
  覆盖率已达 831k px；继续加大 padding 的边际收益已很小（+74% 面积只换来 6 段改善）。
- **计划**：M7 引入**时序跟踪**（按段落逐帧更新 bbox），而不是全段共用一个静态框。

### 2. libass 在 Windows 下不可用

- **现象**：`ffmpeg -vf ass=...` 不产生任何 `fontselect` 记录，libass 未走到字体匹配。
- **影响**：`ass_libass` 后端不可用，默认走 `pil_raster`。
- **判定**：gyan.dev 的 essentials 构建 `fontconfig=MISSING`，且对 `fontsdir` 的兼容性在此环境不稳定。
- **当前策略**：**默认 `pil_raster`**（100% 确定性、完全受控）；
  `ass_libass` 代码保留，供未来换构建或做动效字幕时启用。

### 3. OCR 对英文衬线小字的回读误差

- **现象**：视频回读 CER 0.056（已达标），但个别行仍有字母级错误。
- **定性**：把同样文字渲染成 PNG 直接喂 OCR，CER = **0.000** → 说明是**视频压缩 + 小字号**导致，不是模型能力不足。
- **缓解**：QC 阈值按字符编辑距离设 0.10，主要抓"漏词/错词"而非个别字母。

### 4. 安装包体积偏大（1,096 MB）

`onedir` 产物 2.1 GB，压缩后 1,096 MB。主要构成：
**CUDA/cuDNN 原生库 1.2 GB**（cublasLt 单个 476 MB）、onnxruntime 222 MB、
ffmpeg 222 MB、opencv 126 MB、PySide6 94 MB、av 74 MB、ctranslate2 65 MB。

**为什么不裁**：CUDA EP 缺任何一个 DLL 都会回退 CPU（慢 10 倍），
而目标用户是"NVIDIA 显卡 + 想开箱即用"的人。

**后续可选方案**：把 CUDA 运行库做成安装包的**可选组件**（Inno `[Components]`），
默认不装、检测到 NVIDIA 显卡时提示勾选；或首次运行时按需下载。
当前选择"宁可大，也要开箱即用"。

### 5. 极短句的时间轴抖动

- 时长 < 0.5 s 的字幕，M3 的视觉边界检测容易把边界吸附到相邻帧，误差可达 ±3 帧。
- 当前由 `min_duration_s=0.2` 兜底，不保证准确。

---


## 一点五、v1.0.0 热修（真实用户反馈）

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | **成片没有声音** | PIL 烧录分支用 rawvideo 管道只产出视频流，从未合入音轨（ass_libass 分支有 `-c:a copy`，但该分支在 Windows 上从不执行） | 改为「先渲染 tmp 视频 → 再用 `-map 1:a:0?` 与源视频合流」；`?` 让无音轨视频不报错；并加 `ffprobe` 断言 |
| 2 | **数据目录设置重启后失效** | ① 只有打包入口 `entry.py` 调了 `apply_saved_settings()`，直接跑 GUI 不生效；② 改目录后服务端仍持旧 `runs_root` | GUI 入口也调用应用设置；新增 `POST /config/data-dir` 运行期切换并做可写性校验；设置页改完立即生效（无需重启） |
| 3 | **输出目录缺字幕** | 只产出 final.mp4 | S110 额外导出 `src.srt`/`tgt.srt`，并把 `qc_report.html/json` 一并复制到 output/ |

顺带修掉：

- **译文含中文时烧成"豆腐块"**：翻译降级为 passthrough 时字体仍是 Times New Roman（无中文字形），
  现在检测到 CJK 就自动换用微软雅黑/黑体，并打 `cjk_text_fallback` flag。
- **semi 模式 QC 永远 FAIL**：该模式本就不擦除，漏擦检测全部命中；现在按模式跳过。
- **撇号后多余空格**（`He' s`）在渲染前统一规整。
- **semi 模式产物路径越界**：原视频不在 run 目录内，`relative_to` 会抛错；
  改用硬链接（跨卷退化为复制）把源片挂进 stage 目录。


## 一点六、v1.0.0 第二轮反馈修复

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 设置里改了输出目录，跑完"找不到成片" | 目录其实生效了，但成片埋在 `stages/s110_burnin/output/` 深处 | S110 额外复制到 `<run>/output/`，日志打印【最终成片】绝对路径；历史页产物优先指向它 |
| 2 | "打开成片/打开目录"点了没反应 | `os.startfile` 抛错被静默吞掉 | 统一包 try/except，失败弹 `InfoBar` 并提示检查存储位置 |
| 3 | 左下角「运行目录」按钮点了无效 | 把普通 `PushButton` 塞进 `NavigationInterface.addWidget`，它不会接管点击路由 | 改用 `NavigationPushButton` 并走 `onClick` |
| 4 | 需要"保留中文 + 英文在下" | 只有两种模式 | 新增 `new_bottom`：`S90` 跳过擦除，`S110` 以 `top_left=(cx, bbox.y2+gap)` 画英文 |
| 5 | 想改字幕必须外部工具 | 无编辑入口 | 历史页「编辑字幕」对话框 + `GET /runs/{id}/subtitles`、`POST /runs/{id}/reburn`，只重跑 S110/S120 |

### 这轮踩到的新坑

**重烧必须复用原任务的配置快照。**
第一次实现"只重烧"时直接用默认配置启动，结果把 `new_bottom` 的成片按 `inpaint` 重烧了一遍
（画面上中英叠加，QC CER 0.62）。

修复两处：
1. `Runner.prepare()` 只在快照不存在时才写 `config.used.yaml`（之前会被后续重跑覆盖）；
2. `reburn` 传 `--config <run>/config.used.yaml`。

**模式不同，QC 的判定口径也要不同。**
`semi_transparent` / `new_bottom` 刻意保留原字幕，漏擦检测必然全中；
`new_bottom` 画面同时含中英文字幕，回读 CER 也不可比。现在按模式跳过这两项。

**弯引号**：模型输出 `It’ s`（U+2019）时，只匹配 ASCII `'` 的正则修不掉，
渲染前需要同时覆盖 `'`、`’`、`ʼ`。


## 一点七、v1.0.0 第三轮：字幕编辑器 / 双向翻译 / 底板样式

- **编辑器带视频联动**：左 `QMediaPlayer` + 右表格，点行 `setPosition(start*1000)` 并播放；
  无法解码（缺 HEVC）时只提示、不影响编辑与重烧。
- **双向翻译**：`TranslateCfg.source_lang/target_lang` 放开为 `zh|en`；
  `system_prompt_for()` 按方向选 prompt；`_looks_untranslated()` 按方向判定漏译；
  术语表在 en→zh 时反向使用；S110 对中文目标缩字号 10%。
- **底板样式可配**：`burnin.plate_color` + `plate_alpha`，首页有实时预览。

### 本轮踩的坑

**`--set burnin.plate_color=#3A3A3A` 会被 YAML 当注释吃掉**（解析成 `None`，
报 `Input should be a valid string`）。修法：`_parse_override()` 遇到 `#` 开头直接当字符串。

**首页加面板后控件重叠**：页面是固定布局，内容变高后 Qt 把控件挤到一起。
改成 `QScrollArea` 承载内容，后续再加面板也安全。

**方向信息不能藏在 `OllamaCfg` 里**：`OllamaBackend.cfg` 是 `OllamaCfg`（只有 model/endpoint），
第一版用 `getattr(self.cfg, "target_lang")` 永远拿到默认值。改为构造参数显式传入。


## 一点八、v1.0.0 第四轮：行级操作 / en→zh 实测

- 编辑器新增 **合并 / 在播放处拆分 / 插入 / 删除**，保存走 `replace_all=true` 全量替换，
  新增行会被补上 `segment_id`、继承模板 bbox 后落库；实测 10 条 → 合并+插入+删除 → 9 条，
  成片 SRT 同步为 9 条，重烧 17 秒。
- **en→zh 全链路实测**：用 `tools/make_sample.py --variant en` 生成纯英文硬字幕素材，
  跑完整流水线：10 条译文、0 未译、中文字体 + 字号 ×0.9、音轨保留、QC 回读 CER 0.000。
- **QC 残留学检测按目标语言切换**：目标中文时查"残留英文单词"，目标英文时查"残留中文"。
  之前只查中文，导致 en→zh 场景下漏擦的英文完全逃过检测（本轮实测抓到 1/10）。

### 已知局限

**术语表无法纠正"译错"**：`garnet`（石榴石）被 7B 译成"红宝石"，
反向术语表只在**输出仍含英文原词**时才能替换；译成了另一个中文词就无能为力。
后续可在 zh 目标下加一条"术语必须命中"的二次校验，或换更大的模型。


## 一点九、v1.0.0 第五轮：两处组合 Bug（P0）

### 1. 测试把真实配置写脏了

**现象**：安装后「设置 → 历史目录」显示
`C:\Users\...\Temp\pytest-of-...\test_data_dir_endpoint_switch0\新数据\runs`。

**根因**：`POST /config/data-dir` 会 `persist()` 到**真实** `%LOCALAPPDATA%\hardsub-studio\settings.json`，
而单测没有隔离 `LOCALAPPDATA`，于是跑一次测试就把开发者机器上的真实配置改成了 pytest 临时目录。

**修复（双层）**：
1. 所有会写配置的测试都 `monkeypatch.setenv("LOCALAPPDATA", tmp)`，跑完不再写入真实配置（验证：跑完整套测试后 `settings.json` 不存在）；
2. 程序启动时自愈：`apply_saved_settings()` 若发现 `data_dir` 含 `pytest-of-` / `Temp` 等测试特征，
   直接丢弃并恢复默认，同时 `data_home()` 也拒绝使用这类路径。

> 教训：**测试的副作用面要按"真实世界"评估**——写文件、改注册表、起服务都算。
> 一个没隔离的 `setenv` 就可能污染用户配置，而且只在"这台机器上跑过测试"时才复现。

### 2. 翻译降级是静默的

**现象**：Ollama 明明连着，却直接走 `passthrough`，日志只有一行
「后端 ollama: 不可用」，用户完全看不懂"为什么没翻译"。

**根因**：后端可用性、批翻译失败都只打 INFO；`passthrough` 是"永远可用"的后端，
链式选择自然落到它，且没有任何面向用户的提示。

**修复**：
- 后端不可用 / 批翻译失败 / 单条失败一律 `[错误]` 级日志（GUI 里是红字）；
- 落到 `passthrough` 时额外打 `[告警] 翻译服务异常：… 当前为「未翻译直出」模式`；
- 收尾再打一条 `[错误] 本次翻译未成功：后端=… 未译 N 条`；
- **GUI 收到该告警会弹出持久黄色警告条**（不自动消失），提示检查 Ollama 与模型；
- 报告里新增 `backend_errors` / `degraded_to_passthrough` 字段，便于事后排查。


## 一点十、v1.0.0 第六轮：Ollama「连着但没模型」

**现象**：设置页显示「Ollama 已连接」，翻译却直接降级 passthrough。
新增的告警条写着「Ollama 不可用或模型未下载」，与「已连接」互相矛盾，用户无从下手。

**真正的原因**：`/api/tags` 能返回 200（服务在跑），但模型列表是空的。
根因是 **`ollama app.exe` 守护进程用"它自己的旧环境"重启 serve**：
没有 `OLLAMA_MODELS` 时，服务读默认目录，而模型在 `D:\...\ollama_models`。
只 `taskkill ollama.exe` 没用——守护进程会立刻把 serve 拉回来，环境依旧是错的。

**修复**：

1. `/health` 现在区分"连接"与"模型可用"：
   ```json
   {"ollama_ok": true, "ollama_models": [], "ollama_model": "qwen2.5:3b-instruct",
    "ollama_model_ok": false, "ollama_models_dir": "D:\\...\\ollama_models"}
   ```
2. 设置页展示「已连接 · 模型 2 个 · xxx ✓」；模型缺失时显示
   「已连接，但读不到模型 —— 翻译会降级为直出」，并出现
   **「重启本地 Ollama（带模型目录）」** 按钮。
3. 新增 `POST /ollama/restart`：**先杀 `ollama app.exe` 守护进程**，再杀 serve，
   然后用显式 `OLLAMA_MODELS` 拉起 serve，轮询 `/api/tags` 直到模型出现。

**安装版实测**：

```
坏状态（serve 用 C:\nope\models 启动）:
  ollama_ok=True  models=0  model_ok=False
POST /ollama/restart -> ok=True models=qwen2.5:3b-instruct,qwen2.5:7b-instruct
修复后: ollama_ok=True models=2 model_ok=True
```

**教训**：健康检查不能只看"端口通不通"。**服务可达 ≠ 依赖就绪**，
要检查"这个功能真正需要的东西"（这里是"模型名是否被服务看到"）。


## 一点十一、v1.0.0 第七轮：告警条"过期不撤"

**现象**：截图里 Ollama 明明已经恢复（`已连接 · 模型 2 个 · 3b-instruct ✓`），
首页顶部那条「翻译服务异常 · 未翻译直出」的黄色告警还挂着。

**根因**：告警是 `duration=-1`（不自动消失），只在"开始新任务"时清一次；
用户修好 Ollama 后回到设置页看状态，告警自然还在。另外文案里写死了
`ollama pull qwen2.5:7b-instruct`，而配置实际是 3b。

**修复**：
1. 告警生命周期收敛为三处：
   - 新任务开始 → 清；
   - 本次任务**成功且未降级** → 清（用 `_job_degraded` 记录本轮是否真的降级）；
   - 设置页 `/health` 发现 `ollama_model_ok=true`（环境已恢复）→ 通过
     `MainWindow.clear_translate_banner()` 通知首页清掉。
2. 文案改为不写死模型名，引导用户去「设置 → 系统状态」并点「重启本地 Ollama」。

### 又一次"补丁没生效"

这次修 `_start()` 时，我用字符串替换插入两行，**锚点写的是单行 `self.log.append(f"提交任务：…")`，
而实际文件里它已经被格式化成多行**，`str.replace` 静默什么都没做，脚本还打印了"ok"。
直到单测失败才发现。

**措施**：这类补丁脚本一律 `assert old in s`（并 `assert new not in s` 防重复），
失败就抛错而不是继续——和 CONTRIBUTING 里那条"改代码必须有断言"是同一件事。


## 一点十二、v1.1.0：翻译引擎自定义（收官）

**新增能力**

- 云端 API（OpenAI 兼容）：`api_base / api_key / model` 可配，401/429/5xx 错误分型；
- 本地 Ollama：模型可在界面切换（`/ollama/models`）；
- Token 统计与成本预估：`translate_stats.json` + 日志 + **历史记录表格新列「Tokens / 成本」**；
- API Key 走 **Windows DPAPI** 加密落盘，接口只回 `sk-****abcd`；
- 设置页「翻译服务配置」卡片：测试连接 / 保存 / 清除 Key。

**待办状态更新**

| 项 | 状态 |
|---|---|
| 用量显示到历史记录 | ✅ 已完成（v1.1.0） |
| 云端 API 接入 | ✅ 已完成 |
| 本地模型切换 | ✅ 已完成 |
| 批量队列（输入目录） | ⬜ 未开始 |
| `ass_libass` 修复 | ⬜ 未开始（Windows 上不可用，仍走 pil_raster） |
| 擦除残留（约 4/19 段） | ⬜ 模型能力边界，未解决 |
| 术语表无法纠正"译错" | ⬜ 未解决（`garnet→红宝石`） |

**版本号**：1.0.0 → **1.1.0**（重量级功能：自定义翻译引擎）。

## 一点十三、v1.2.0：视频链接下载与整体优化（收官）

### 本版改动

- **下载模块**（yt-dlp）：`backends/downloader/yt_dlp.py`（URL 校验/DRM 拒绝/文件名清洗/取消清理/进度回调）+ `server/downloads.py`（独立 DownloadManager，并发 1~2、排队、ffprobe 校验）+ 首页「粘贴链接下载」入口 + `/download(s)` 端点 + WS 独立下载消息（download_job/download_progress/download_done/download_error，节流 5%/0.5s）；
- **整体优化**：`/history` 坏数据容错（降级不 500）、Broadcaster 计数与告警/快照降级、`_emit` 异常留痕、API 读取损坏 JSON 返回 409、阶段产物契约校验（存在→JSON→模型三层，strict 新产物 fail fast，历史读取降级）。

### 下载相关已知限制（如实说明）

1. **yt-dlp 站点适配可能随平台改版失效**：站点改版/升级反爬后，旧版 yt-dlp 可能无法解析；需升级 yt-dlp 或换链接。
2. **公开视频页常受限**：本机实测 YouTube 测试视频页 → 映射为「站点要求登录或人机验证（风控）：可尝试启用浏览器 Cookie 后重试，或改用其他链接」，未硬绕；**公开直链 MP4 下载正常**。
3. **Cookie 隐私**：默认不读取浏览器 Cookie；仅当用户在「高级选项」中显式展开并选择 Chrome/Edge/Firefox 时才启用，且界面有红色隐私提示。Cookie 选择不写日志、不落盘、不出现在错误信息/响应里；下载结束后释放引用。请仅在下载自己有权访问的内容时使用。
4. **DRM / 付费内容不支持**：检测到 `has_drm` 或会员/付费限制直接拒绝并返回中文说明，不尝试绕过。
5. **播放列表不支持批量**：明确拒绝，仅支持单个视频链接。
6. **下载失败始终可回退手动拖入**：失败/取消都会保留输入框链接；可直接把本地文件拖进首页继续处理。
7. **下载与处理相互独立**：下载不进入 `/history`，不占用处理流水线单槽；取消下载不影响处理任务，取消处理不影响下载；处理中下载完成只记 pending，任务结束后才填入拖拽区，不会自动开始处理。

### 无硬字幕视频的优雅收尾

公开直链样本（w3schools `mov_bbb.mp4`）没有硬字幕，暴露了两处原本会在空字幕时崩溃的问题，已修：

- `s70_translate`：0 条字幕不再抛 `没有字幕片段可翻译`，改为产出空字幕并跳过翻译（stage version 1→2）；
- `s11_burnin` 调用的 `build_ass()`：0 条字幕时 `segments[0]` IndexError，改为返回合法空 ASS（只有样式头、无 Dialogue）。

结果：**无硬字幕视频也能完整跑完 S00~S120**，output/final.mp4 + qc_report 正常产出（QC PASS）。

### 测试稳定性记录

- 开发过程中全套测试曾出现 1 次时序敏感失败（随后重跑均通过）；
- v1.2.0 收尾连续 3 次全量测试：**488 passed / 488 passed / 488 passed**（约 37~39s），未复现；此前偶发一次为机器负载下的时序敏感用例（cancel/download 等待类），已记录备查。

## 二、工程教训（八轮排雷）

### 教训 1：执行了 ≠ 生效了

`s90_inpaint` 每轮都返回成功、都写出 `clean_video.mp4`、都报告 962 帧，
但有一半的擦除打在错误位置。

**根因**：一次字符串替换式补丁把新逻辑插到了错误位置，旧分支仍在执行，
而产物看起来"正常"（像素确实被改了）。

**措施（已落地）**：关键操作加**量化效果断言**——
s90 在贴回前检查 `mean|blended - crop|`，小于 2 灰阶直接抛 `StageError`，拒绝静默漏擦。

**推广**：任何"修改了某个区域"的操作，都要有"区域确实变了"的断言，
不能只信返回值。

### 教训 2：修边界问题，先确认边界本身怎么定义

连续两轮栽在同一个物理事实：**OCR 行框不含柔化投影**。

- 第 1 轮：mask 用 `seg.bbox + 0.35×h` → 投影在框外，漏擦；
- 第 2 轮：我改成"帧内重定位 + 笔画检测" → `text_mask` 只抓"亮+强梯度"，
  **暗投影同样抓不到**，问题换个位置又出现。

实测数据：`seg.bbox.h = 33px`，而"字 + 投影"实际跨度 **69px**——**OCR 框只有真实高度的 48%**。

**措施**：放弃比例估算，改用绝对像素覆盖（1.2×字高上下、0.6×字高左右）。

### 教训 3：指标非单调变化 = 指标本身失真

某次调参后：0.45 → 11/19，0.85 → 8/19，硬矩形 → 9/19。

**"擦除越来越好，漏擦却回升"是不可能的**。非单调性说明噪声大于信号，
应该换度量而不是继续调参数。

**措施**：QC 的漏擦检测改为整帧 OCR + 空间交集过滤 + 置信度与长度双门限 + 2/3 帧投票。

### 教训 4：小图纹理极易引发 OCR 幻觉

早期 QC 把 `clean` 视频裁成 561×65 的小图喂 RapidOCR，检测"是否还有中文"。

某轮我一度判定为"误报"——但换上整帧 OCR + 空间过滤后，漏擦数反而升到 10/19，
证明**字是真的还在**。小图既可能幻觉，也会因为缺乏上下文而漏检。

**措施（已落地）**：**永不裁小图做残留判定**，一律整帧 OCR，只统计中心点落在 bbox 内的结果。

### 教训 5：抽样验收必须覆盖全部条目

我用 t=8/15/25 三帧目检，恰好都落在"已擦干净"的段落，得出了"成片干净"的错误结论；
QC 全量 19 段才发现 58% 的段落有残留。

**措施**：验收一律全量；必须抽样时，样本要覆盖**边界**（首/末/最短/最长段）。

### 教训 6：调试要用最直接的观测

前面四轮我反复用"patch 次数""抽样帧"等**间接指标**推断根因，每次都错。

最后用一分钟画出"mask 框（红）vs 真实文字框（绿）"的叠加图，一眼定性。

**措施**：怀疑坐标/覆盖类问题时，第一件事是**把框画出来**，不是读代码猜。

---

### 教训 7："开发能跑" ≠ "打包能跑"

v1.0.0 第一次交付的 Setup.exe 在真机上一跑就崩：

```
错误: 阶段 s20_detect 失败: No package metadata was found for rapidocr-onnxruntime
```

`rapidocr_onnxruntime` 内部用 `importlib.metadata.version()` 查自己的版本。
PyInstaller 的自动分析只跟踪 **import**，看不见这类**运行期才发生的元数据查询**，
于是 `_internal\` 里没有对应的 `*.dist-info`。

**同一类坑还有第二个**：RapidOCR 的 OCR 模型（`ch_PP-OCRv4_det/rec`）是包内的
数据文件，不是 Python 模块，同样不会被自动收集。只补 metadata 的话，
错误会从"查不到版本"变成"找不到模型"，仍然卡在同一阶段。

**修法（两件都要做，见 `packaging/hardsub-studio.spec`）：**

```python
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

# ① importlib.metadata 的数据源
for _pkg in ["rapidocr-onnxruntime", "onnxruntime", "faster-whisper",
             "ctranslate2", "httpx", "fastapi", "uvicorn", "PySide6", ...]:
    datas += copy_metadata(_pkg)

# ② 包内自带的数据文件（模型/字典/模板）
datas += collect_data_files("rapidocr_onnxruntime")
datas += collect_data_files("faster_whisper")
```

**验收方式必须是"用打包产物真跑一遍流水线"，而不是"双击能开窗口"。**
本次的验证方法：对打包后的 exe 执行

```powershell
hardsub-studio.exe --run-pipeline run -i video.mp4 --run-dir <tmp> --only s00_probe
hardsub-studio.exe --run-pipeline run -i video.mp4 --run-dir <tmp> --only s10_extract
hardsub-studio.exe --run-pipeline run -i video.mp4 --run-dir <tmp> --only s20_detect   # 崩溃点
hardsub-studio.exe --run-pipeline run -i video.mp4 --run-dir <tmp> --only s30_ocr
```

修复后四步全部 `rc=0`，OCR 产出 68 行（与开发环境一致），才算真的通过。

**衍生教训**：验证脚本本身也要按真实依赖顺序走。
我第一次验证安装版时直接用 `--only s10_extract`，报"缺少 s00 的 meta 产物"，
差点误判成产品缺陷——`--only` 不会自动补依赖，必须先跑 s00。

**推广规则**：任何第三方面向"插件/模型/版本探测"的库，
进打包清单时都要问两句——**它读不读自己的 dist-info？它包内有没有数据文件？**
两个问题的答案都是"是"，就得显式声明。

### 教训 8：原生库（CUDA/cuDNN）不会自己进包，而且"加目录"不等于"能加载"

打包版第一次跑真实视频，s90 直接失败：

```
错误: 阶段 s90_inpaint 失败: CUDA EP 未生效（实际 ['CPUExecutionProvider']）
Failed to load cublas64_13.dll / cudart64_13.dll: ... was frozen
```

**两个独立原因：**

1. **DLL 根本没打进包**：`onnxruntime-gpu` 的 CUDA EP 依赖
   `site-packages/nvidia/{cu13,cudnn}/bin/**` 下的 15 个 DLL（约 1.2 GB），
   PyInstaller 不会自动收集——它只跟踪 Python import。
   修法：spec 里遍历 `nvidia/**/*.dll` 加进 `binaries`，保持相对目录结构：

   ```python
   _nvidia = Path(sysconfig.get_paths()["purelib"]) / "nvidia"
   for _dll in _nvidia.rglob("*.dll"):
       binaries.append((str(_dll), str(_dll.relative_to(_site).parent)))
   ```

2. **只 `os.add_dll_directory()` 不够**：onnxruntime 加载 `providers_cuda.dll`
   走的是 `LOAD_WITH_ALTERED_SEARCH_PATH`，**不查** `AddDllDirectory` 注册的目录，
   于是 `cublasLt64_13.dll` 依然"找不到"。
   修法：按依赖顺序**显式 `ctypes.WinDLL(全路径)`** 把 DLL 载入进程
   （cublas → cublasLt，cudnn64_9 → 其余 cudnn_*），Windows 解析依赖时会优先命中已加载模块。

**顺带发现**：这个"只加目录不 LoadLibrary"的写法在**开发环境**下也会失败——
之前之所以能跑，是因为早先直接调了 `ort.preload_dlls()`。改成自定义预加载后
开发环境同样回退 CPU，等于把打包问题提前在开发环境复现了一遍，反而更容易排查。

**验收方式**：给 exe 加了 `--cuda-check` 子命令（退出码 0=GPU 可用，3=回退 CPU），
在安装版上执行得到 `providers=['CUDAExecutionProvider','CPUExecutionProvider']`、
真实跑 1.mp4 全流程 184 s、擦除 8.6 fps，才算通过。

**推广规则**：任何依赖**原生库**的 Python 包（CUDA/OpenMP/MKL/VC++ 运行库），
打包后都要用"创建会话/加载模型"这类真实动作验证，不能只看 import 是否成功。

## 三、设计决策记录

| 决策 | 理由 |
|---|---|
| `dilation` 定版为**绝对 1.2×字高（上下）/ 0.6（左右）** | 比例系数追不上投影跨度；矩形覆盖虽大但 LaMa GPU 耗时不变 |
| `mask.refine = false`（矩形，不做笔画细化） | 笔画细化会漏掉投影与抗锯齿边缘，"留字"是不可接受的红线 |
| burnin 默认 `pil_raster` | libass 在 Windows 下字体匹配不可靠，且会静默回退 |
| 翻译默认 `qwen2.5:7b-instruct` | 3B 会出现**整行错位**（第 1 条输出第 2 条内容），7B 无此问题 |
| 翻译兜底三层 | 批翻 → 检出中文单条重翻 → 术语表确定性替换 |
| 三级质量门 | `check_alignment`（错位）→ `untranslated` flag（语言）→ QC 回读 CER |
