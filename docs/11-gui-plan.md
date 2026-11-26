# M7 GUI 方案与阶段一计划

> 状态：**方案待确认，未开工**。
> 目标：把 CLI 工具升级为带「左侧历史导航 + 主操作区 + 实时进度 + 结果预览」的桌面程序。

---

## 一、技术选型：为什么是 PySide6 而不是 Tauri

### 取证（本机实测）

| 依赖 | 状态 | 影响 |
|---|---|---|
| Node / npm / pnpm | **MISSING** | Tauri 前端无法构建 |
| Rust / cargo | **MISSING** | Tauri 核心无法编译 |
| rustup 下载 | 走 GitHub，**本机不通** | 第一步就卡死 |
| WebView2 运行时 | 已安装 | Tauri 唯一就绪的依赖 |
| PySide6 6.12 / PySide6-Fluent-Widgets 1.11 | PyPI 可装 | 原生路线全通 |

### 对比

| 维度 | PySide6 + qfluentwidgets | Tauri + Vue |
|---|---|---|
| 技术栈数量 | **1**（Python） | 3（Rust + Node + Python 后端） |
| 本机可构建 | ✅ | ❌ 缺 Rust/Node 且源不通 |
| 安装包体积 | ~80 MB（onedir） | ~10 MB + Sidecar Python |
| 与现有代码耦合 | 直接复用 `Runner` / 契约 | 需额外 HTTP 层 + 序列化 |
| 视频预览 | QMediaPlayer（HEVC 依赖系统解码器） | `<video>`（同样依赖 WebView2 解码） |
| 样式现代化 | qfluentwidgets 接近 Win11 Fluent | 更自由 |
| 打包 | PyInstaller 一条命令 | Tauri 打包 + Python sidecar 两套 |

**结论：选 PySide6 + qfluentwidgets。**

但**架构上仍然先做服务层**（FastAPI + WebSocket），理由不是"为了 Tauri"，而是：

1. **进度推送**天然是流式的，HTTP 轮询既丑又慢；
2. **取消**需要能在另一进程里杀掉流水线，服务层是天然的隔离点；
3. **崩溃隔离**：流水线里 torch/CUDA 崩溃不应该带走窗口；
4. 契约一旦定好，未来换 Web 前端只是换客户端。

即：**GUI 是本地服务的客户端**，而不是直接 `import Runner`。

```
┌─────────────────────────┐        HTTP / WS         ┌──────────────────────────┐
│ PySide6 桌面客户端       │ ◀──────────────────────▶ │ FastAPI 本地服务          │
│ · 左侧历史列表           │   127.0.0.1:随机端口      │ · POST /run  启动任务      │
│ · 主区拖拽 + 开始/取消   │   + 一次性 token         │ · WS /ws/progress 推送     │
│ · 进度条 + 滚动日志      │                          │ · GET /history 历史        │
│ · 成片预览（打开播放器） │                          │ · GET /qc/{run_id} 报告    │
└─────────────────────────┘                          └────────────┬─────────────┘
                                                                  │ subprocess
                                                     ┌────────────▼─────────────┐
                                                     │ hsr run（子进程）         │
                                                     │ S00 → S120                │
                                                     └──────────────────────────┘
```

**为什么用子进程跑流水线**：`--only`/断点续跑已经现成；取消 = 终止进程树；
CUDA 上下文随进程退出彻底释放（与 M5 的"阶段间卸载"策略一致）。

---

## 二、目录结构

```
hardsub-studio/
├─ src/hardsub/
│  ├─ server/                     # ← 阶段一新增
│  │  ├─ __init__.py
│  │  ├─ app.py                   # create_app()：路由装配 + 端口/token
│  │  ├─ deps.py                  # 依赖注入（settings / job manager）
│  │  ├─ jobs.py                  # JobManager：单槽队列、子进程、取消
│  │  ├─ progress.py              # 日志 → (stage, pct, line) 解析器
│  │  ├─ history.py               # 扫 runs/，读 manifest + qc_report
│  │  ├─ routes.py                # REST
│  │  ├─ ws.py                    # WebSocket
│  │  └─ schemas.py               # DTO（pydantic）
│  ├─ ui/
│  │  ├─ app.py                   # 现有 Gradio（保留，作 review 用）
│  │  └─ desktop/                 # ← 阶段二新增
│  │     ├─ main.py               # QApplication 入口
│  │     ├─ main_window.py        # FluentWindow：侧边栏 + 堆叠页
│  │     ├─ api_client.py         # HTTP/WS 客户端（含重连）
│  │     ├─ pages/
│  │     │  ├─ home_page.py       # 拖拽区 + 参数 + 开始/取消
│  │     │  ├─ history_page.py    # 历史列表（时间/视频/CER/漏擦/状态）
│  │     │  ├─ qc_page.py         # QC 详情（指标卡 + 失败帧）
│  │     │  └─ settings_page.py   # 模型、并发、显存策略
│  │     ├─ widgets/
│  │     │  ├─ drop_zone.py       # 拖拽上传
│  │     │  ├─ stage_progress.py  # 13 段进度条（分段着色）
│  │     │  ├─ log_view.py        # 滚动日志（过滤/暂停跟随）
│  │     │  └─ result_card.py     # 成片卡片（打开/打开目录/播放）
│  │     └─ theme.py              # 深浅色
│  └─ runtime/progress_hook.py    # ← 阶段一：给重型阶段加进度回调
├─ launcher.py                    # ← 阶段三：环境自检 + 拉起服务 + 拉起 GUI
├─ packaging/
│  ├─ hardsub_gui.spec            # PyInstaller（只打 server + desktop）
│  ├─ build.ps1
│  └─ app.manifest                # DPI / 长路径
└─ tests/
   ├─ unit/test_progress_parser.py
   └─ integration/test_server_api.py
```

---

## 三、接口契约（阶段一定稿）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | `{ok, version, ffmpeg_ok, ollama_ok, gpu}` |
| GET | `/history?limit=50` | 历史列表，按时间倒序 |
| GET | `/qc/{run_id}` | 返回 `qc_report.json` + 失败帧 URL 列表 |
| GET | `/artifact/{run_id}/{path}` | 产物下载（final.mp4 / tgt.srt / qc.html） |
| POST | `/run` | body: `{video_path, overrides?, run_id?}` → `{job_id}` |
| POST | `/cancel/{job_id}` | 终止进程树 |
| POST | `/open/{run_id}?what=video\|folder` | 调系统默认程序打开 |
| WS | `/ws/progress` | 下行消息见下 |

**WebSocket 下行消息**

```jsonc
{"type":"stage",   "stage":"s90_inpaint","title":"擦除硬字幕","status":"running","pct":0.42}
{"type":"log",     "stage":"s90_inpaint","line":"擦除 420/962 帧"}
{"type":"job",     "job_id":"...","status":"done","run_id":"...","elapsed_s":236}
{"type":"error",   "message":"...","stage":"s60_align"}
```

**进度百分比算法**：按阶段实测耗时加权（见 `docs/` 耗时表），
阶段内用日志进度行推进；没有进度的阶段按时长估算 —— 只做"大致可见"，不承诺精确。

---

## 四、阶段一开发计划（5 个可验收小步）

| # | 内容 | 产物 | 验收 |
|---|---|---|---|
| **P1.1** | server 骨架：`create_app()`、`/health`、`/history` | `server/app.py` `history.py` | `pytest` 起 TestClient，返回 2 条假 run |
| **P1.2** | JobManager：子进程启动 `hsr run`、单槽队列、取消（terminate 进程树） | `jobs.py` | 启动→取消→进程消失，端口不泄漏 |
| **P1.3** | 日志→进度的解析器 + `progress_hook` | `progress.py` `runtime/progress_hook.py` | 单测覆盖 13 种阶段日志；擦除阶段能给出 0~100% |
| **P1.4** | REST 补全：`/run` `/qc` `/artifact` `/open` + token 校验 | `routes.py` `schemas.py` | 越权请求 401；路径穿越被拒 |
| **P1.5** | WebSocket 推送 + 集成测试 | `ws.py` | 真跑 32s 视频，前端能收到 ≥13 条 stage 消息 |

**P1.3 需要改流水线代码**（唯一一处）：给 s30/s50/s90 的输出加统一格式进度行：

```
PROGRESS: 420/962
```

`progress.py` 解析它 → 阶段内百分比。这是低风险改动，但要 bump 对应 stage version。

### 阶段一不做

- 不做打包（阶段三）
- 不做 UI（阶段二）
- 不做批处理队列（P1 是单槽；批处理在 M7 后半）

---

## 五、风险与对策

| 风险 | 对策 |
|---|---|
| 端口冲突 / 本机其它程序访问 | 只绑 `127.0.0.1`，随机端口，一次性 token 注入 GUI |
| 子进程输出缓冲导致进度卡顿 | `-u` 关缓冲 + 按行读（`bufsize=1, text=True`） |
| 取消时 ffmpeg 孤儿进程 | `taskkill /T /F /PID`（进程树） |
| 日志量大（擦除每帧） | 前端只保留最近 500 行，服务端节流（≥100ms 合并） |
| HEVC 预览不能播 | "打开播放器"为主，内嵌播放为可选（失败给提示） |

---

## 六、需要你确认的三点

1. **服务层是否接受**（而不是 GUI 直接调 `Runner`）？我强烈建议要，否则取消/崩溃隔离难做。
2. **PySide6 路线确认**（依据：本机无 Rust/Node 且 GitHub 不通）。
3. **打包形态**：`onedir`（启动快、~80 MB）还是 `onefile`（单文件、启动慢 3~5 s）？
   我建议 `onedir`，配合你要求的 `launcher.py` 做环境检测，安装包保持轻。

确认后我从 **P1.1** 开始，每步给「改动清单 → 命令 → 测试 → 预期输出」。
