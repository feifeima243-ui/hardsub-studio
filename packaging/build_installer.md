# 安装包编译指南

产物：`packaging/output/hardsub-studio-setup-v1.0.0.exe`（约 316 MB）

---

## 一、方式 A：一键脚本（推荐）

前置：已用 `packaging/build.ps1` 生成 `dist\hardsub-studio\`。

```powershell
# 安装 Inno Setup（只需一次）
winget install --id JRSoftware.InnoSetup --silent --accept-package-agreements --accept-source-agreements

# 程序 + 安装包一起构建
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_installer.ps1

# 只重编安装包（复用现有 dist）
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_installer.ps1 -SkipBuild
```

脚本会自动定位 `ISCC.exe`，常见位置：

| 安装方式 | 路径 |
|---|---|
| winget（当前用户） | `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe` |
| 官方安装包（全体用户） | `C:\Program Files (x86)\Inno Setup 6\ISCC.exe` |

---

## 二、方式 B：图形界面手动编译

1. 下载安装 Inno Setup 6：<https://jrsoftware.org/isdl.php>
2. 打开 **Inno Setup Compiler**
3. `File → Open` 选择 `packaging\installer.iss`
4. 按 **Ctrl+F9**（或菜单 `Build → Compile`）
5. 产物在 `packaging\output\` 下

> 前提：`dist\hardsub-studio\` 必须已存在，否则会报 "Source file not found"。
> 若没有，先跑 `powershell -File packaging\build.ps1`。

---

## 三、安装包做了什么

| 项 | 说明 |
|---|---|
| 安装目录 | 默认 `{autopf}\hardsub-studio`（Program Files，需 UAC）；支持自定义路径 |
| 快捷方式 | 桌面（可选任务）+ 开始菜单（程序 / 使用说明 / 卸载） |
| 卸载 | 控制面板「应用和功能」中可见，卸载时清理安装目录残留的 `runs`、`logs` |
| 用户数据 | **不落安装目录**：程序写到 `%LOCALAPPDATA%\hardsub-studio\{runs,logs}`，卸载保留 |
| 完成页 | 显示 `after_install.txt`（Ollama 安装与模型拉取说明） |
| 首启提示 | 若检测不到 Ollama，弹一次可跳转下载页的提示（之后不再打扰） |

### 数据路径规则

程序启动时按以下规则决定写哪里：

```
打包版：%LOCALAPPDATA%\hardsub-studio\runs   \logs
源码版：<仓库根>\runs                        \logs
```

实现见 `src/hardsub/runtime/appdirs.py`。这条规则是为了避免装到 `C:\Program Files`
后因为无写权限而失败（或数据被重定向到 VirtualStore 里用户找不到）。

---

## 四、静默安装 / 卸载（用于自动化测试）

```powershell
# 装到指定目录（当前用户，不需要管理员）
.\hardsub-studio-setup-v1.0.0.exe /VERYSILENT /CURRENTUSER /SUPPRESSMSGBOXES /NORESTART `
    /DIR="D:\test-install"

# 卸载
& "D:\test-install\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES
```

`/CURRENTUSER` 需要 `.iss` 里的 `PrivilegesRequiredOverridesAllowed=commandline`，
本仓库已配置。

---

## 五、常见问题

**Q: 编译报 `Couldn't open include file ... ChineseSimplified.isl`**
Inno Setup 默认不带简体中文语言文件（属于 Unofficial 语言包）。
当前 `.iss` 已改为仅用默认英文界面，不再依赖该文件。

**Q: 安装包多大？**
316 MB（lzma2 压缩）。解压后约 914 MB，主要是 PySide6 / onnxruntime / opencv / ffmpeg。

**Q: 为什么不做单文件安装包？**
安装包本身已经是单文件；程序本体用 onedir，避免每次启动解压上百 MB。

**Q: 杀毒软件报毒？**
PyInstaller 产物偶发误报（无签名）。给 exe 做代码签名可显著降低误报率，本项目暂未签名。
