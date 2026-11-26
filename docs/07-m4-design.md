# M4 设计（纸面 + 骨架）：翻译

> 状态：**骨架已落地，后端未实现**。等 ①a/④ 的 GT 数据验收通过后进入实现。
> 本文档不包含依赖 CER/边界误差数据的决策（例如断行阈值），那些留到 M4 实现时再定。

---

## 1. 分层与文件

```
backends/translate/
├─ base.py      Protocol + 批处理 + 长度截断 + 缓存 + 空格卫生
├─ prompt.py    system/user prompt 模板 + 编号回复解析
├─ registry.py  build_translate()：M4 实现阶段接 ollama/argos/passthrough
└─ __init__.py  对外导出
```

**没有实现任何具体后端**：`build_translate()` 目前直接抛 `TranslateUnavailable`（exit 11），
避免"配置里写着 ollama 但跑起来静默降级"。

## 2. 翻译后端协议

```python
class TranslateBackend(Protocol):
    name: str
    def available(self) -> tuple[bool, str]: ...          # 不能抛异常
    def translate(self, items, *, context=None) -> list[str]: ...  # 等长、同序
    def close(self) -> None: ...
```

- `available()` 返回 `(可用?, 说明)`，供 `fallback_chain` 决策，**不允许抛异常**——
  否则"后端不可用"会变成"整个流水线崩"；
- `translate()` 必须返回与输入**等长同序**的列表。条数不符由调用方检测并重试/回退。

## 3. Prompt 设计

### 3.1 system

要点（已写入 `SYSTEM_PROMPT` 并被单测断言）：

1. 只输出译文，不解释、不加引号、不保留中文（品牌名除外）；
2. 输入是编号列表 → 输出**条目数完全相同**的编号列表，不合并不拆分；
3. 每条一行、尽量简短，符合字幕阅读习惯；
4. 数字/单位/专有名词按术语表；
5. 英文标点后一个空格、标点前无空格、不出现连续空格。

### 3.2 user

```
[术语表（必须遵守）]
- 蓝宝石 → sapphire
...

[上文参考（不要翻译）]
- 上一句原文
...

请翻译下面 N 条字幕（每条不超过 M 个字符），输出同样条数的编号列表：
1. 原文一
2. 原文二
```

- `context` 取前后各 `context_lines` 条原文，只作参考，不翻译；
- `max_chars` 来自 M6 的字体度量（见 §4），M4 阶段可为 `None`；
- 回复用 `parse_numbered_reply()` 解析，条数不符返回 `None` → 触发重试或降级到单条翻译。

## 4. 长度约束

**规则**：英文行宽 ≤ 安全区宽度。

```
max_chars = floor(safe_width_px / avg_char_width_px)
avg_char_width_px ≈ 0.52 × font_size   (serif)
                   ≈ 0.50 × font_size   (sans)
safe_width_px = 画面宽 - 2 × safe_margin_px
```

- 具体像素值**等 M6 字体度量回填**（现在只有公式，不猜数字）；
- 超长时 `clamp_translation()` 在**词边界**截断，并去掉尾随标点，返回 `truncated=True`；
- 截断条目会打 `flag=truncated`，在 review UI 里可见——不静默截断。

## 5. 空格规则（翻译输出侧）

| 规则 | 实现 |
|---|---|
| 连续空格压成一个 | `tidy_spacing()` |
| 标点前不留空格 | `tidy_spacing()` |
| 中英混排（品牌名保留中文）时中英之间一个空格 | `tidy_spacing()` |
| 数字与单位之间一个空格（`1280 RMB`） | 由 prompt 约束 + `tidy_spacing()` 校验 |

> 注意与 s60_align 的 `restore_spacing` 区别：
> 那个修的是 **OCR 源文本**（中文模型吞空格），这里管的是 **英文译文**的排版卫生。

## 6. 缓存

key = `sha256(归一化文本 | src | tgt | model | prompt_version | glossary_hash)`

- 文本归一化（折叠空白）→ 同一句的空白差异不产生新条目；
- `prompt_version` 变更（模板语义变化）→ 全量失效，避免用旧译文；
- `glossary_hash` 变更 → 相关条目失效；
- 落盘为单个 JSON，**整体原子写**（`.tmp` + replace），不做每条 IO；
- 统计 `hits/misses/hit_rate`，写进 M4 报告。

## 7. 术语表草案（`configs/glossary.yaml`，M4 落地时补全）

| 类别 | 中文 | English |
|---|---|---|
| 品类 | 戒指 / 项链 / 手链 / 吊坠 / 耳环 | ring / necklace / bracelet / pendant / earrings |
| 宝石 | 蓝宝石 / 红宝石 / 石榴石 / 钻石 / 祖母绿 | sapphire / ruby / garnet / diamond / emerald |
| 材质 | 18K金 / 铂金 / 银 / 玫瑰金 | 18K gold / platinum / silver / rose gold |
| 工艺 | 镶嵌 / 满镶 / 切工 / 火彩 / 净度 | setting / pavé setting / cut / fire / clarity |
| 尺寸 | 号（戒指尺寸）/ 卡（克拉） | size / carat |
| 营销 | 显贵 / 高级 / 不跌份 | looks expensive / premium / doesn't cheapen it |

> 术语表只影响**用词一致性**，不改变条目结构。

## 8. 测试（已完成，28 条）

`tests/unit/test_m4_translate.py`：

- **批处理**：均分、空输入、非法 size、保序；
- **上下文**：排除自身、窗口为 0、边界钳制；
- **长度截断**：不超限、按词断、去尾标点、None 不限、压缩空格；
- **缓存**：命中/未命中、key 对 model/prompt/glossary 敏感、对空白不敏感、落盘再读；
- **prompt**：编号列表、术语表、上下文、条数不符返回 None、中文编号容错；
- **空格卫生**：折叠、标点前空格、中英之间单空格；
- **mock 后端**：满足 Protocol、`available()` 不抛、坏回复可被检测。

## 9. 明确不动的部分

| 决策 | 为什么等 |
|---|---|
| 断行阈值（几行、每行多少字符） | 需要 ①a 的 CER + M6 字体度量 |
| 是否需要"翻译后回译校验" | 需要 ④ 的时间轴稳定后再评估成本 |
| 是否对 OCR 低置信条目跳过翻译 | 需要 ①a 的 CER 分布 |
