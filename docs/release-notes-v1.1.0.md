# 硬字幕工坊 v1.1.0 发布说明

**发布日期**：2026-12-11
**安装包**：`hardsub-studio-setup-v1.1.0.exe`（1,103 MB）
**SHA256**：`e1b5e514a0c70febb10fc05ba3a904798a0ce705c8d22ed6d391dd5be460457e`

---

## 一句话

这一版把「翻译」从"只能跑本地小模型"升级成**可自由选择翻译引擎**：本地 Ollama 任选模型，或接入任意 OpenAI 兼容云端 API（OpenAI / 通义千问 / DeepSeek / vLLM / 中转站），并实时统计 Token 与费用。

---

## 新增功能

### 1. 翻译引擎自定义

- **本地 Ollama**：首页下拉框直接列出本机已装模型（`qwen2.5:3b` / `qwen2.5:7b` 等），随选随用，无需改配置文件。
- **云端 API**：支持一切 OpenAI 协议服务，填写 `API Base` + `API Key` + `模型名` 即可，例如：
  - OpenAI：`https://api.openai.com/v1` + `gpt-4o-mini`
  - 通义千问：`https://dashscope.aliyuncs.com/compatible-mode/v1` + `qwen-max`
  - DeepSeek：`https://api.deepseek.com/v1` + `deepseek-chat`

### 2. Token 统计与成本预估

- 每次任务记录**输入 / 输出 Token**（云端取 `usage`，本地取 `prompt_eval_count / eval_count`）；
- 按内置价格表估算**美元 / 人民币**费用（本地模型标注"免费"）；
- 显示位置：处理日志、`translate_stats.json`、**历史记录新增「Tokens / 成本」列**。

### 3. 密钥安全（DPAPI）

- API Key 使用 **Windows DPAPI 加密**后存入 `%LOCALAPPDATA%\hardsub-studio\settings.json`，**仅当前用户可解密**；
- 界面与接口只显示 `sk-****abcd`，明文永不出现在前端或日志；
- 发起翻译时 Key 通过**环境变量**注入子进程，不会出现在命令行参数或进程列表中。

### 4. 设置页「翻译服务配置」

- 引擎切换（本地 / 自定义 API）、API Base、带小眼睛的密码输入框、模型名称；
- **测试连接**按钮：实际发送一句话验证，成功弹绿条、失败弹红条并给出具体原因；
- 保存配置 / 清除已存 Key。

---

## 体验改进

- 本地模型不可用时的告警条新增建议：「也可以在设置页切换为云端 API 引擎」。
- 历史记录表头不再被裁切，"视频"列自适应剩余宽度。

---

## 稳定性与错误处理

- 云端调用错误分型：**401/403**（Key 无效，不重试）、**429**（限流，退避重试）、**404**（模型不存在）、**5xx**（重试）、网络不通（提示检查代理）；
- 所有失败均以 `[错误]` 级别写入日志，并触发界面上的黄色告警条，不再静默降级为"未翻译直出"；
- Ollama 健康检查区分「服务连上」与「模型可用」，并支持一键带正确模型目录重启。

---

## 安装

1. 运行 `hardsub-studio-setup-v1.1.0.exe`（需要管理员权限，安装到 `Program Files`）；
2. 默认数据目录：`%LOCALAPPDATA%\hardsub-studio`，可在「设置 → 存储位置」改到空间更大的盘；
3. 安装体积约 **2.2 GB**（含 CUDA 运行库，离线可用，无需联网下载模型）。

**环境要求**

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11 x64（本版在 Windows 11 实测） |
| GPU | 可选。NVIDIA 显卡会自动启用 CUDA；无 GPU 时回退 CPU，擦除速度约慢 10 倍 |
| 本地翻译 | 需自行安装 Ollama 并 `ollama pull qwen2.5:7b-instruct`（推荐 7B，3B 易串行） |
| 云端翻译 | 需自备 API Key |

---

## 已知限制（如实说明）

- **擦除残留**：约 4/19 段落仍会留下淡影，属 LaMa 模型能力边界；
- **术语表无法纠正"译错"**：如 `garnet` 被译成"红宝石"，术语表只能修正"输出里仍含原词"的情况；
- `ass_libass` 字幕渲染在 Windows 上不可用，当前统一走 PIL 光栅化（视觉一致）；
- 短句（<1s）的时间轴仍有轻微抖动。

---

## 升级说明

从 v1.0.x 升级：直接覆盖安装即可，历史任务与设置（含已加密的 API Key）会自动保留。

---

## 校验

```powershell
Get-FileHash .\hardsub-studio-setup-v1.1.0.exe -Algorithm SHA256
# e1b5e514a0c70febb10fc05ba3a904798a0ce705c8d22ed6d391dd5be460457e
```

---

## 提交记录

- `b17e4d4` OpenAI 兼容翻译后端（错误分型 + 重试）+ Token 统计与成本预估 + 动态 Ollama 模型
- `58a1b11` 翻译引擎配置（DPAPI 加密 Key / 模型列表 / 测试连接）+ 首页引擎下拉 + 设置页配置卡
- `5e4fe38` 历史记录 Tokens/成本列 + 告警文案补充云端选项；版本号升至 1.1.0
