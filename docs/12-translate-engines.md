# 翻译引擎自定义：设计与实施计划

> 目标：本地模型 / 云端 API 可切换，带 Token 统计与成本预估，API Key 安全存储。
> 状态：**S1 已完成**（后端引擎 + 统计）· S2 UI 与服务端接口待做 · S3 打包验收待做

---

## 一、改造规模

| 模块 | 内容 | 估量 |
|---|---|---|
| 一 后端引擎 | 新增 `openai_compat.py`；`ollama.py` 支持动态模型 + usage；registry 接线 | ~220 行 |
| 二 Token/成本 | `TokenUsage` + 价格表 + s70 汇总落盘 | ~120 行 |
| 三 UI | 首页引擎/模型下拉；设置页"翻译服务配置"卡片；3 个接口 | ~350 行 |
| 四 安全 | DPAPI 加密 Key、接口不回传明文、测试连接 | ~150 行 |

**结论**：三天步可以交付，S1 已落地。

---

## 二、S1（已完成）

### 后端

| 文件 | 变更 |
|---|---|
| `backends/translate/openai_compat.py` | **新增**：`POST {api_base}/chat/completions`，支持 OpenAI / dashscope 兼容模式 / vLLM / 中转站 |
| `backends/translate/ollama.py` | 新增 `model_override`（界面选择优先于配置）、`usage` 采集 `prompt_eval_count/eval_count` |
| `backends/translate/base.py` | 新增 `TokenUsage`、`PRICING` 价格表、`estimate_cost()` |
| `backends/translate/registry.py` | 接线 `openai_compat` |
| `stages/translate.py` | 汇总 usage → `report.json` + **`translate_stats.json`**，日志打印统计 |

### 错误分型（模块一第 3 点）

| HTTP | 处理 |
|---|---|
| 401 / 403 | 立即失败，提示"API Key 无效或无权限"，**不重试** |
| 429 | 提示"云端限流"，按 `retries` 退避重试 |
| 404 | 提示"接口或模型不存在"，附带 URL 与 model |
| 5xx | 退避重试 |
| 网络不通 | 提示检查网络/代理/API Base |

失败信息会以 `[错误]` 出现在日志，并沿用已有的"翻译服务异常"黄色告警条。

### Token 与成本

```json
// runs/<id>/stages/s70_translate/translate/translate_stats.json
{
  "backend": "ollama", "model": "qwen2.5:3b-instruct",
  "usage": {"prompt_tokens": 4733, "completion_tokens": 199, "total_tokens": 4932, "requests": 11},
  "cost": {"model": "qwen2.5:3b-instruct", "known": false, "usd": 0.0, "cny": 0.0}
}
```

价格表覆盖 `gpt-4o-mini / gpt-4o / qwen-max / qwen-plus / qwen-turbo / deepseek-*`，
按模型名**子串匹配**；未命中按 0 计并标记 `known=false`（例如本地 Ollama）。
折算汇率固定 7.2，仅作量级参考。

实测（en→zh，10 条）：输入 4733 / 输出 199 token，11 次请求，本地模型不计费。

---

## 三、S2 计划（下一步）

**服务端**

- `GET /ollama/models`：读 `/api/tags` 返回已装模型列表（供首页下拉）
- `GET /config/translate`：回 `{engine, ollama_model, api_base, model, has_key}` —— **永不回 Key 明文**
- `POST /config/translate`：保存配置；Key 用 **Windows DPAPI**（`CryptProtectData`）加密后
  写入 `%LOCALAPPDATA%\hardsub-studio\settings.json`，仅当前用户可解
- `POST /config/translate/test`：用给定配置发一句 "Hi"，连通返回 `{ok, latency_ms, message}`

**UI**

- 首页：语言旁边加「翻译引擎」下拉（本地模型 / 云端 API），本地时再显示模型下拉
- 设置页：新增「翻译服务配置」卡片（API Base / API Key 密码框 / 模型 / 测试连接）
- 运行时把 Key 通过 **环境变量** 注入子进程（不进命令行参数，进程列表看不到）

---

## 四、S3 计划

- 用 stub 云端 + 真实 Ollama 各跑一次端到端，核对 token 与成本显示
- 重新打包 Setup.exe，安装版验证配置持久化与 Key 加密
- 文档：README「翻译引擎」章节 + Known Issues 更新
