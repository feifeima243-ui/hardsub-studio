# Windows 安装与首次运行（M0）

> 目标：一台干净的 Windows 11 机器，从零到 `hsr doctor` 全绿。
> 全过程不需要管理员权限，不改系统 PATH。

---

## 0. 前置检查

```powershell
python --version          # 如果是 3.14 / 3.12，都行——但本项目只用 3.11
where.exe conda           # 可选：有 conda 时会自动建 hsr311 环境
```

本机实测：conda base 是 **3.14.6**，torch / paddle 都没有 3.14 轮子，所以**必须单独建 3.11**。
`scripts\bootstrap_env.ps1` 会自动处理，不需要你手动 `conda create`。

---

## 1. 建环境（幂等，可重复执行）

```powershell
cd hardsub-studio
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_env.ps1 -Dev
```

做了四件事：

1. 找 3.11 解释器：`-PythonExe` → `$env:HSR_PY311` → conda 的 `hsr311` → PATH → 用 conda 现建；
2. 在项目下建 `.venv`（不污染全局）；
3. `pip install -r requirements\dev.in`；
4. `pip install -e . --no-deps`，让 `hsr` 命令可用。

> **为什么必须加 `-ExecutionPolicy Bypass`**
> Windows 默认禁止运行 `.ps1`（`running scripts is disabled on this system`）。
> 加参数只对本次进程生效，不修改系统策略，比 `Set-ExecutionPolicy` 安全。

生成的版本锁文件：`requirements\base.lock` / `requirements\dev.lock`（`pip freeze` 产物，供复现）。

## 2. 激活

```powershell
.\.venv\Scripts\Activate.ps1
hsr version
```

不想激活就直接用全路径：`.\.venv\Scripts\hsr.exe ...`。

## 3. 体检

```powershell
hsr doctor
```

期望看到：Python 3.11 + venv、GPU 型号与显存、FFmpeg 一行 `未找到`（第一次必然如此）。
机器可读版本：`hsr doctor --json`。

## 4. 安装内置 FFmpeg

```powershell
hsr fetch-ffmpeg --allow-network
```

- 下载 `ffmpeg-release-essentials.zip`（**约 120 MB**，含 `ffmpeg.exe` + `ffprobe.exe`，带 `libass`、`libx264`）；
- 用官方 `.sha256` 校验，首次成功后**把哈希钉住**（`tools\bin\ffmpeg\.pinned.sha256`），后续必须一致；
- 安装到 `tools\bin\ffmpeg\bin\`，并写 `BUILD.json` 记录版本与能力；
- 校验 `subtitles` / `ass` / `drawtext` 滤镜与 `libx264` 编码器，缺任何一个都会报错而不是等到烧字幕时才发现。

**网络慢是正常的**：本机实测 gyan.dev 单连接约 110–200 KB/s，120 MB 大约 6–18 分钟。
下载支持**断点续传**（`.part` 文件 + HTTP Range），中断后重跑同一命令会接着下。

```powershell
hsr doctor        # 此时 FFmpeg 一行应为 OK，且"烧录能力"四项全绿
```

## 5. 验证

```powershell
# 探测真实视频
hsr probe -i "C:\Users\<you>\Desktop\tiktok\Jewelry Video\1.mp4"

# 验证 Stage 框架 + 内容哈希缓存
hsr run --demo --run-dir runs\demo     # 第一次：3 个阶段 done
hsr run --demo --run-dir runs\demo     # 第二次：3 个阶段 skipped

# 单元测试
python -m pytest -q
```

---

## 常见问题

### `running scripts is disabled on this system`

用 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_env.ps1`，不要直接 `.\scripts\bootstrap_env.ps1`。

### `hsr` 命令找不到

`.venv\Scripts` 没在 PATH。用 `.\.venv\Scripts\hsr.exe`，或先 `Activate.ps1`。

### 控制台中文乱码

CLI 启动时已强制 `sys.stdout` 走 UTF-8。若仍乱码，执行：

```powershell
chcp 65001
$env:PYTHONUTF8 = "1"
```

### `hsr ... --json | python -` 报 `Unexpected UTF-8 BOM`

这是 PowerShell 5.1 管道的问题，不是本工具的问题（管道会把输出转成 UTF-16/BOM）。
改用文件重定向，并以 `utf-8-sig` 读：

```powershell
cmd /c ".venv\Scripts\hsr.exe doctor --json > out.json"
python -c "import json,io;print(json.load(io.open('out.json',encoding='utf-8-sig'))['checks'])"
```

### 公司网络下载不动

1. 先确认能访问 `pypi.tuna.tsinghua.edu.cn`（pip 镜像已在 `%APPDATA%\pip\pip.ini` 配好）；
2. FFmpeg 只有一个源（gyan.dev）。若完全不通，手动下载后解压到 `tools\bin\ffmpeg\`，
   确保存在 `tools\bin\ffmpeg\bin\ffmpeg.exe` 与 `ffprobe.exe`，`hsr doctor` 会自动认出（source=toolchain）。

### 剪映/CapCut 自带的 ffmpeg 能用吗

不自动使用。它是裁剪过的构建（无 `libass`、无部分滤镜），烧字幕会静默失败。
`hsr doctor` 会把它列在"发现其他 ffmpeg"里作为提示，但不会选它。
确需使用可显式指定：`--set runtime.ffmpeg_path=...`，此时能力校验仍会拦下不达标的构建。

---

## 附录 A：`drawtext` 的字体来源（M1 实验）

`hsr doctor` 里这条构建是 `fontconfig=MISSING`，所以合成样本不能靠 `drawtext` 的 `font=` 默认字体。

| 写法 | 结果 |
|---|---|
| `drawtext=text=ABChsr:fontsize=48:...`（不给字体） | **rc=0 且出图**，但 stderr 有 3 条 `Fontconfig error: Cannot load default config file`，字体是静默回退的 |
| `drawtext=font='Microsoft YaHei':...` | 同上，rc=0 + fontconfig 报错，不可信 |
| `drawtext=fontfile='C\:/Windows/Fonts/msyh.ttc':...` | **可用**（引号 + 反斜杠转义冒号） |
| `drawtext=fontfile=C\:/...`（不加引号） | 失败：`No option name near '/Windows/...'` |
| `drawtext=fontfile='C:/Windows/Fonts/msyh.ttc'`（冒号不转义） | 失败：filtergraph 解析错误 |

结论：`drawtext` 能用，但"静默回退 + 只能靠转义字符串拼路径 + 给不了字宽度量"三条加起来不适合本工程。
合成样本与 M6 的 `pil_raster` 后端统一走 `hardsub.subs.raster`（PIL 光栅化）。

## 附录 B：libass 在无 fontconfig 构建下如何加载字体（M1 实验）

这是 M6 最大的不确定性，提前在 M1 实测掉。

**方法**：把一个系统 TTF 的 family name 改成独有值 `HsrProbe 9F3A`（系统字体库里确定不存在），
放进临时 `fontsdir`，用 ASS 指定该 family，分别渲染"带 fontsdir"与"不带 fontsdir"两帧，比较像素。

**结果**：

```
libass 日志:  Using font provider directwrite (with GDI)

带 fontsdir :  fontselect: (HsrProbe 9F3A, 400, 0) -> HsrProbe9F3A   ← 命中了我们放进目录的字体
不带 fontsdir:  fontselect: (HsrProbe 9F3A, 400, 0) -> ArialMT       ← 静默回退到 Arial，无任何 warning
两图差异    :  max=255, mean=20.9, 12510 个像素不同
```

**结论（已据此调整 M6 方案）**：

1. **没有 fontconfig 不影响 `fontsdir`**。libass 用的是 DirectWrite provider，仍会扫描
   `ass_set_fonts_dir` 登记的目录，字体文件能被正确加载；
2. **字体找不到时是静默回退**：rc=0、stderr 无 warning，只在 `-loglevel verbose` 的
   `fontselect:` 行里能看出用了 `ArialMT`。这正是"看起来成功、其实字体全错"的坑；
3. 所以 M6 的烧录顺序调整为：
   - **第一优先**：`ass_libass` + `fontsdir` + **`fontselect` 日志断言**（必须看到 `-> <指定 family>`）；
   - **第二优先**：`pil_raster`（PIL 光栅化，完全确定性）；
   - "把字体装进系统字体目录"降为**第三**方案（需要写 `%LOCALAPPDATA%\Microsoft\Windows\Fonts`，且受字体缓存影响）。
