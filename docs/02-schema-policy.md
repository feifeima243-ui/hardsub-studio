# 产物 schema 策略

从 **M1** 起，`runs/` 里开始出现会被后续阶段反复读取的真实产物。
一旦字段语义变化，"用新代码解析旧产物"会得到**看起来正常、实际错位**的结果 —— 这是最难查的一类 bug。
所以定死下面三条规则。

---

## 1. 版本号规则

| 变化类型 | 是否需要升 `SCHEMA_VERSION` |
|---|---|
| 新增**可选**字段（有默认值，旧产物语义不变） | 否 |
| 新增必填字段 | **是** |
| 删除 / 重命名字段 | **是** |
| 字段语义变化（单位、坐标系、含义） | **是** |
| 只改校验逻辑（例如 tighten 一个 range） | 否，但要在 CHANGELOG 里写 |

当前：`SCHEMA_VERSION = 1`。

受管产物（带 `schema_version` 的顶层容器）：

- `VideoMeta`（`stages/s00_probe/meta.json`）
- `Subtitles`（`segments/segments_*.json`）
- `RunManifest`（`manifest.json`）
- `QCReport`（`qc/qc_report.json`）

非受管：`frame_index.jsonl`、`shots.json`、`plan.json`、`masks.npz` 等中间文件。
它们的变化由**阶段版本号**（`StageSpec.version`）负责失效，不享受跨版本兼容承诺。

## 2. 读取规则（代码已强制）

```python
# hardsub/contracts/schema.py
load_versioned(path, Model)   # 版本不符直接抛 SchemaMismatch
```

- 版本不匹配 → **报错**，不尝试解析；
- 报错信息必须给出可执行动作：
  `该版本没有迁移路径，请用 hsr run --force 或 hsr stage run <stage> --force 重跑。`
- 缺 `schema_version` → 同样报错（不猜版本）。

单元测试覆盖：`tests/unit/test_m1_components.py::test_check_version_*`。

## 3. 何时写迁移

只有在**同一份产物需要跨版本共用**时才写迁移（例如用户有一批历史 run 不想重跑）。
本项目的默认立场是 **重跑优先**：硬字幕处理本身是分钟级，迁移代码的维护成本高于重跑。

如果将来确实需要迁移，规则是：

1. 新增 `hardsub/contracts/migrations/v{n}_to_v{n+1}.py`，函数签名 `migrate(data: dict) -> dict`；
2. 注册到 `MIGRATIONS` 表，`load_versioned` 在版本不匹配时先查表；
3. 迁移必须是**纯函数、可重复执行**，且迁移后写入新版本号；
4. 迁移路径连续（v1→v2→v3），不做跨版本跳跃。

## 4. 阶段版本与 schema 版本的分工

| 关注点 | 用什么 |
|---|---|
| 产物**格式**变了，旧文件读不了 | `SCHEMA_VERSION` |
| 阶段**算法**变了，产物格式没变但内容不同 | `StageSpec.version` |
| 输入**内容**变了 | 内容哈希（自动） |
| 配置变了 | 配置切片哈希（自动） |

改 `StageSpec.version` 会让该阶段及其下游重跑（下游靠上游产物哈希判定，内容相同则跳过）。
