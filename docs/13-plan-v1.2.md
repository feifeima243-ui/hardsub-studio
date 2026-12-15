# v1.2 方案：整体优化 + yt-dlp 下载模块

> 状态：**全部完成（v1.2.0 已发布）**——步骤 1~8 全部落地；下载模块、契约校验、容错与 WS 可观测性均已交付

---

## 主线一：整体优化（3 项，均为"有实测证据"的缺陷/风险）

### A. 坏数据会让历史记录接口整体 500（已复现）

**证据**（本机实测 `summarize_run()`）：

```
QC 指标类型错（"oops"） → ValidationError: QcSummary.cer ... unable to parse string
translate_stats 的 usage 是字符串 → AttributeError: 'str' object has no attribute 'get'
```

`scan_runs()` 的 docstring 写着"坏目录跳过而不是报错"，但循环里直接 `summarize_run(child)`
没有任何 try/except —— **一个坏 run 会让整个 `/history` 返回 500**。

**改动**
- `server/history.py`
  - `_qc_summary`：`metrics` 必须是 dict；每个字段做数值类型收敛，非法值置 `None`；
  - `_usage_summary`：`usage`/`cost` 必须是 dict，类型不符直接返回 `{}`；
  - `scan_runs`：每个 run 单独 try/except，异常时生成一条 `degraded` 摘要（`status=incomplete`、
    `error=...`）继续扫描，并在日志里记一次。
- `ui/desktop/pages/history_page.py`：对 `qc`、`usage_*` 字段做类型判断（目前已有部分，补齐）。
- **风险**：低。字段只做降级，不改变正常路径。老 run 无统计仍是 `-`。

### B. WebSocket 异常路径"静默死掉"，没有可观测性

**证据**
- `server/jobs.py:216-222` `_emit()` 里 `except Exception: pass` —— 广播/进度跟踪一旦抛错，
  前端**什么都收不到，也没有任何日志**；
- `server/ws.py`：`progress_ws` 里 `except RuntimeError: pass`；`snapshot_provider()` 没有保护，
  快照构造失败会直接断开 WS 且不留信息；
- `Broadcaster` 没有计数器：丢了多少消息（队列满 / 循环已关闭）完全不可知。

**改动**
- `server/ws.py`
  - `Broadcaster` 增加单调计数器：`connections`、`sent`、`dropped_overflow`、`dropped_closed`、
    `serialize_errors`；暴露 `stats()`；
  - `publish()` 在 loop 关闭时计数并写**一次性** warning 日志；
  - `progress_ws`：快照构造 try/except，失败时发送 `{"type":"snapshot","jobs":[],"error":"..."}` 而不是断连；
    外层 `except Exception` 记日志 + 计数，不再裸 `pass`。
- `server/jobs.py`：`_emit()` 捕获后写日志（同类异常只记一次，避免刷屏）+ 计数；
- `server/app.py`：`/health` 增加 `ws` 统计字段（仅本机接口，无敏感信息）。
- **风险**：低。消息格式不变，只增加字段与日志；已有 WS 测试继续跑，再补：
  队列满丢最旧、慢消费者、快照异常、loop 关闭后 publish 不抛。

### C. 阶段产物契约校验只查"文件存在"，没有 schema 校验

**证据**
- `orchestrator/stage.py:46-50` 默认 `validate()` 只 `Path(p).exists()`；
- 全部 stage 没有一个覆盖 `validate()`；只有 `align / segment / translate` 在自己 run 里
  用 `model_validate` 构造了输出（写了就一定合法），其余阶段的 JSON 产物没有二次校验；
- 下游读 JSON 用 `json.loads` 裸读（`StageContext.read_upstream_json`），坏文件要到下游才炸，
  报错位置与真正原因相距很远。

**改动**
- `orchestrator/stage.py`
  - `StageSpec` 增加 `validators: tuple[tuple[str, type[BaseModel]], ...] = ()`
    （逻辑产物名 → 契约模型）；
  - 默认 `validate()` 增加：声明了 validator 的产物必须 **存在 + 可解析 + 通过模型校验**；
    未声明的保持原行为；
  - 报错信息写明"阶段 / 产物名 / 字段"，便于定位。
- 首批接入（不改变任何生成逻辑，只加校验）：
  - `s00_probe.meta` → `VideoMeta`
  - `s40_segment` / `s60_align` / `s70_translate` 的字幕 JSON → `Subtitles`
  - `s120_qc.report_json` → `QCReport`
- **风险**：中低。若历史实现写出的字段比模型宽/窄，会在阶段结束时报错（这本来就是想抓的）。
  上线前用**现有 run 目录的产物离线回放校验**一遍，确认全部通过再接入；不通过就先补模型而不是放宽校验。

### 不做的事（避免为优化而重写）

- 不重写任何稳定阶段算法（detect / ocr / inpaint / burnin）；
- 不重写 UI 框架；
- `pages/home_page.py`（498 行）与 `pages/settings_page.py`（453 行）体量偏大，但**只做"顺手拆分"**：
  主线二的下载入口会让首页继续变大，计划把"底板样式面板"和"翻译服务配置卡片"抽成独立 widget，
  纯搬代码不改变行为（带 GUI 测试保护）。

---

## 主线二：yt-dlp 下载模块

### 范围与非目标

只做一件事：**下载到本地并返回文件路径**。
- 不解析视频内容、不改 S00~S120 任何逻辑；
- 不做播放列表批量（`noplaylist=True`）；
- 默认**不读取浏览器 Cookie**；提供可选项时必须显式勾选并展示隐私风险提示；
- **不支持 DRM**（检测到 `has_drm` 直接拒绝并给出中文说明）。

### 组件

```
src/hardsub/backends/downloader/yt_dlp.py   # 封装 YoutubeDL
src/hardsub/server/downloads.py             # DownloadManager + WS 消息
src/hardsub/ui/desktop/pages/home_page.py   # "粘贴链接下载" 入口
configs/default.yaml                        # download 配置段
```

**`backends/downloader/yt_dlp.py`**
```python
class DownloadError(HsrError)          # 统一错误类型
class DownloadCancelled(HsrError)
def download_video(url, dest_dir, *, max_height=1080, cookies_browser=None,
                   progress_cb=None, cancel_event=None) -> DownloadResult
```
- `format="bv*[height<=?{max}][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b"`，`merge_output_format="mp4"`；
- `outtmpl=<dest>/%(title).80s.%(ext)s`，文件名做 Windows 非法字符清洗；
- `noplaylist=True, socket_timeout=30, retries=3, quiet=True, noprogress=True`；
- 进度 hook → `{status, downloaded, total, pct, speed, eta, filename}`；
- 取消：`cancel_event` 置位时 hook 抛 `DownloadCancelled`；
- 错误翻译：私密/会员/需要登录/Unsupported URL/网络不可达/DRM → 中文可执行提示；
- **Cookie**：默认 `cookiesfrombrowser=None`；只有显式传 `cookies_browser` 才启用
  `cookiesfrombrowser=(browser,)`。

**`server/downloads.py`**
- `DownloadManager`（独立于 `JobManager`，下载是 IO 型，不占流水线单槽）；
- `submit(url)` 返回 `job_id = dl-xxxxxxxx`；
- WS 消息沿用现有格式：
  - `{"type":"stage","job_id":..,"stage":"download","title":"下载视频","state":"running","stage_pct":0,"global_pct":0}`
  - `{"type":"progress","job_id":..,"stage":"download","stage_pct":..,"global_pct":..}`
  - `{"type":"log","job_id":..,"stage":"download","line":..}`
  - 完成：`{"type":"job","job_id":..,"state":"done","video":..,"downloaded_path":..,"run_dir":""}`
- 端点：`POST /download`（`{url, cookies_browser?}`）、`POST /download/{id}/cancel`、
  `GET /downloads`（快照，供 WS 重连使用）。
- URL 校验：只允许 `http(s)`；拒绝本地路径/`file:`/`javascript:`。

**GUI**
- 首页虚线拖拽区下方新增「粘贴链接下载」卡片：
  - 输入框 + 「下载」按钮 + 进度条 / 状态文字；
  - 小字提示：**不支持 DRM 内容；下载失败可直接把本地文件拖进来**；
  - 折叠的「高级」：浏览器 Cookie 下拉（不使用 / Chrome / Edge / Firefox）+ 红色隐私提示：
    "开启后会读取本机浏览器的登录 Cookie，存在隐私风险，仅在必要时使用"；
- WS 收到 `stage=="download"` 的消息 → 更新下载进度条；
- `state=="done"` → 自动把 `downloaded_path` 填进拖拽区（`drop.select(path)`），
  用户确认后点「开始处理」走现有流程；
- `state=="failed"` → 红色 `InfoBar` 显示清晰错误，输入框保留链接可重试。

**打包**
- `packaging/hardsub-studio.spec`：`collect_submodules("yt_dlp")`（extractor 大量为懒加载，
  不 collect 会在冻结版报 ImportError）；安装版实测一次真实下载。
- 体积预计 +15~20 MB。

### 端到端验证计划

1. **单元**（不联网）：
   - 用 fake `YoutubeDL` 验证：成功返回路径、进度回调换算、DRM 拒绝、错误翻译、取消；
   - `DownloadManager`：提交/进度/完成/失败/取消消息，以及 URL 校验。
2. **真实链接**：
   - 先用一个稳定的公开直链 MP4（走 yt-dlp generic extractor，不依赖站点反爬）；
   - 再试一个公开视频页（YouTube / B 站等）——若当前网络或站点风控限制，如实记录，不硬说成功；
3. **全链路**：下载文件 → 拖入区（自动填充）→ 跑完整流水线（用 `semi_transparent` 省时）→
   检查 `output/`；确认识别、擦除、翻译、烧录、质检全部跑通。

---


### 打包注意（yt-dlp）

- yt-dlp 的 extractor 大量是**懒加载**的（`yt_dlp.extractor.lazy_extractors`），
  PyInstaller 静态分析抓不全 → 打包 spec 必须加 `collect_submodules("yt_dlp")`；
- 依赖固定在 `pyproject.toml` 与 `requirements/base.in`（`yt-dlp==2026.12.12`）；
- 本步不打包，等主线二-3 一起处理 spec 与安装版验证。


### 主线二-3 验证记录（2026-12-15）

- spec 已加入 `collect_submodules("yt_dlp")`；
- 打包体积：dist 2,166 → **2,172 MB**；安装包 1,103 → **1,109 MB**（+6 MB，低于预估的 +15~20 MB，因 yt_dlp 源码压缩进 PYZ）；
- 安装版实测（`--serve`，真实公开直链 MP4 `https://www.w3schools.com/html/mov_bbb.mp4`）：
  `POST /download` → done，`downloaded_path=E:\hardsub-studio\downloads\mov_bbb.mp4`（788,493 字节，与 Content-Length 一致）；
  证明冻结版 yt_dlp 与 extractor 懒加载模块可正常导入（否则会 ImportError）。


### 主线二-4 验证记录（2026-12-15）

- 公开直链 MP4（`https://www.w3schools.com/html/mov_bbb.mp4`，无硬字幕）：
  `POST /download` → done（788,493 B）→ 填入拖拽区 → 用户确认 `POST /run`（semi_transparent）→ S00~S120 全部完成
  → `output/final.mp4`（637,409 B）+ `qc_report.html/json`（QC PASS，n_segments=0）；再调用 `/runs/{id}/subtitles`（200，0 条）
  与 `/runs/{id}/reburn`（done）验证编辑/重烧链路；
- 公开视频页（YouTube 两个测试视频）→ 均被映射为「视频不可用/地区受限」或「站点要求登录或人机验证（风控）：可尝试启用浏览器 Cookie 后重试」，**未硬绕，如实记录**；
- 数据目录切换：`/config/data-dir` 后下载落到新目录 `downloads/`；重启服务后 `runs_root` 与 `downloads/` 路径保持（用隔离 LOCALAPPDATA 验证）；
- 下载不进 `/history`（下载后 `/history` 仅处理 run；`/downloads` 独立列表）。

## 风险表

| 风险 | 等级 | 缓解 |
|---|---|---|
| yt-dlp 站点适配频繁失效（YouTube 需要 JS runtime / 风控） | 中 | 固定版本便于回归；错误以中文说明；**始终可手动拖入本地文件继续** |
| 下载模块引入后打包缺失隐藏导入 | 中 | spec 显式 `collect_submodules("yt_dlp")`；安装版实测下载一次 |
| Cookie 选项的隐私风险 | 中 | 默认关闭；显式勾选 + 红色提示；Cookie 不落盘、不写日志 |
| DRM / 付费内容 | 低 | 检测 `has_drm` 拒绝并说明；错误信息明确 |
| 文件系统：非法文件名 / 磁盘不足 / 超大文件 | 低 | 文件名清洗 + 磁盘空间预检 + 可取消 |
| 契约校验上线后误伤历史产物 | 中 | 先离线回放现有 run 产物验证；失败时修模型/定位真问题，不放宽校验 |
| 历史记录降级字段影响前端 | 低 | 字段可空；表格按空显示 `-`；补 GUI 测试 |
| WS 新增字段破坏现有消费方 | 低 | 只加字段不改既有字段；既有测试 + 新测试 |

---

## 实施顺序（每步按老格式交付）

| 步骤 | 内容 |
|---|---|
| 1 | 主线一 A：历史/设置坏数据容错（含单测） |
| 2 | 主线一 B：WebSocket 可观测性与异常路径（含单测） |
| 3 | 主线一 C：阶段产物契约校验（先离线回放，再接入） |
| 4 | 主线二-1：`backends/downloader/yt_dlp.py` + 单测（fake） |
| 5 | 主线二-2：`server/downloads.py` + 端点 + 单测 |
| 6 | 主线二-3：首页入口 + Cookie 风险提示 + 打包 spec |
| 7 | 主线二-4：真实链接端到端 + 安装版验证 |
| 8 | 文档（README / Known Issues / Release Notes）+ 版本号与 tag（如确认升 v1.2.0） |

## 待确认

1. 下载用**独立 DownloadManager**（不占流水线单槽、可与处理并行）——确认？
2. Cookie 选项按"默认关 + 高级折叠 + 红色提示"实现——确认？
3. 真实测试链接：先用公开直链 MP4 + 再试一个公开视频页；如你有指定链接请给。
4. 完成后是否升 **v1.2.0** 并打 tag、推送？
5. 顺手拆 `home_page` / `settings_page` 的两块 widget 是否纳入本版？
