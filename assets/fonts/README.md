# 字体资源清单

阶段一**不做**字体识别：用户手选。但默认值必须合理，否则下拉框一打开全是错的。

M1 起 `configs/default.yaml` 里有一张 `glyph_class → 默认字体` 的映射：

```yaml
fonts:
  font_candidates:
    serif: Noto Serif CJK SC      # 两个真实样本的字幕都是衬线体
    sans: Noto Sans CJK SC
    rounded: ""                   # 留空 = 必须用户手选，UI 会拦住
    handwritten: ""               # 留空 = 必须用户手选
```

`glyph_class` 来自 `StyleHint`（M6 从原字幕像素判定，与字体识别无关）。

## 为什么必须同时准备衬线体

M1 实测的两个真实样本（`1.mp4` / `2.mp4`）：

- 720×1280 竖屏、衬线体（宋/仿宋风格）、白色字 + 柔和暗色投影（无硬描边）；
- 字幕基线在画面 **73%~78%** 高度，单行，水平居中，字高约 28~34px。

如果 M6 默认只塞 `Noto Sans CJK`，换成英文后**字形风格会明显偏离原片**（黑体 vs 宋体）。
所以默认候选按 `glyph_class` 分档是必需的，不是锦上添花。

## 建议字体与许可

| 字体 | 许可 | 用途 | 获取 |
|---|---|---|---|
| Noto Sans CJK SC | OFL-1.1 | `sans` 默认、UI 默认 | https://github.com/notofonts/noto-cjk/releases |
| Noto Serif CJK SC | OFL-1.1 | `serif` 默认 | 同上（Serif/ 目录） |
| Inter | OFL-1.1 | 英文替代（拉丁为主的片源） | https://github.com/rsms/inter |
| Roboto | Apache-2.0 | 英文替代 | Google Fonts |
| 微软雅黑 / 宋体 / 黑体 | **微软专有（不可再分发）** | 仅当 `fonts.allow_system_fonts: true` 且用户自担风险 | 系统自带 |

OFL 允许打包与再分发（保留许可文件即可），所以 `assets/fonts/` 里可以放 Noto 系列；
**不要把微软字体放进仓库**——本仓库也不会打包它们。

## 目录约定

```
assets/fonts/
├─ README.md                       # 本文件
├─ NotoSansCJKsc-Regular.otf       # 需自行下载（M6 会提供 hsr fetch-fonts）
└─ NotoSerifCJKsc-Regular.otf
```

M6 会新增 `hsr fetch-fonts`，从镜像下载并校验 sha256；在此之前手动放置即可。
`hsr doctor` 在 M6 起会检查 `fonts_dir` 下是否存在默认候选字体，缺失时给明确提示
（**不允许**静默回退到系统字体，见 `docs/01-install-windows.md` 附录 B 的实测结论）。

## 中文字体识别为什么不能指望现成模型

- **Lens**（mixfont）：只覆盖 1000+ 开源/Google 字体，偏拉丁；且许可为"仅个人/学术/非商用"。
- **YuzuMarker.FontDetection**：MIT，但训练场景偏漫画/拉丁字形，对中文字体细分能力弱。

所以阶段二的首选是 `corpus_match`（本地字体库渲染候选字 + 二值化比对 IoU/SSIM），
Lens/YuzuMarker 只作为可插拔补充，且默认关闭。
