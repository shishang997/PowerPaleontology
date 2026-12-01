# Markdown 文献抽取管道重构方案书

本文档是唯一实现依据。实现时不得添加、删除或合并本方案未说明的功能；遇到方案未覆盖的情况，应停下来向用户确认。

项目文件地址在：D:\.science\PowerPaleontology

## 0. 目标与非目标

### 0.1 目标

1. 将 `.md` 文献正文限定在指定区间内，后续所有抽取操作只使用该区间的 chunk 文本。
2. 将 Markdown 的每个内容 block 切成独立 chunk。
3. 用 GeoGPT 替换本地字典属种名匹配，识别目标属种、其在原文中的精确位置，以及每个目标名称下的 synonymy/history。
4. 修改 mention 与 scope 的构建逻辑，取消“mention 前后 2 个 chunk”的上下文扩展；每个 `scientific_name` 只保留一个 scope。
5. 将混合检索结果划分为 `DIRECT_EVIDENCE`、`SCOPE_CONTEXT` 和 `COMPARISON_EVIDENCE`，删除 `AMBIGUOUS_CONTEXT`，新增 `SYNONYMY_AND_HISTORY`。
6. 将最终抽取总结模型从 GeoGPT 改为 Gemini API。
7. 简化抽取 prompt。
8. 将 `scripts/` 下所有入口解耦为单步骤模块，并用 `scripts/main.py` 做全流程 debug 控制。
9. 删除 `data/output` 中全部结果和 `tests/` 下全部代码文件。

### 0.2 非目标

1. 不重写 MinerU API、SQLite 存储引擎、embedding 模型或向量库。
2. 不实现新的测试框架，也不在本次任务中新增测试代码。
3. 删除旧的 PBDB 字典属种名发现代码，而不是将其保留为备选路径或 dead code。
4. 不修改 `data/1.md`、`data/1.pdf`、`data/1.pdf.extracted.txt`、`data/1.pdf.systematic.txt` 等输入文件。
5. 不删除 `packages/geogpt_adapter`，因为目标属种识别阶段仍使用 GeoGPT；只将其从最终抽取总结阶段移除。

## 1. 术语约定

### 1.1 Block

Block 是 Markdown 解析后的逻辑内容单元，继续沿用 `packages/mineru_adapter/src/powerpaleontology_mineru_adapter/parser.py` 中 `_markdown_to_blocks()` 的规则：

1. Markdown 标题是一个 `heading` block。
2. 连续非空行是一个 block，遇到空行结束。
3. 整段代码块是一个 `code` block。
4. 整行 Markdown 图片是一个 `figure` block。
5. 含表格行的 block 推断为 `table`。
6. 含列表项的 block 推断为 `list`。
7. 其他文本是 `text`。

本项目需要把 `_markdown_to_blocks()` 从 MinerU adapter 的私有函数改为可公开复用的 Markdown block 解析函数，但不得改变现有解析规则。

### 1.2 Chunk

Chunk 是检索层单元。新管道中一个 Block 只能生成一个 Chunk；不再使用相邻 block 合并、1000 字符二次切分和段落重打包逻辑。

### 1.3 Mention

Mention 是目标属种在原文中的精确出现位置。每个 mention 必须保存：

1. 原文逐字名称 `verbatim_name`，例如 `Eumorphotis sp. cf. E. multiformis`。
2. 规范属种名 `scientific_name`，例如 `Eumorphotis multiformis`。
3. 分类阶元 `taxon_level`。
4. 所在 `chunk_id`。
5. 所在自然句 `sentence_text`。
6. 原文字符区间 `char_start`、`char_end`。

`verbatim_name` 用于最终展示和抽取目标；`scientific_name` 用于 mention 去重、scope 分组和标记。`char_start` 和 `char_end` 是目标名称在 `chunk_id` 对应 chunk 文本中的起止字符下标，采用 Python 左闭右开约定；它们用于校验模型没有改写名称、定位所在自然句和所在 chunk。`chunk_id` 是识别阶段必须返回的定位键，用于快速找到对应 chunk 的 page/bbox 信息并正确推导 scope。最终抽取记录必须继续保留 `record.scientific_name` 字段。

### 1.4 Synonymy / history

Synonymy/history 是识别阶段从原文中定位到的同物异名、命名历史或异名列表文本。它们不是目标 mention，不参与 scope 边界，不作为 chunk 的 text 或 section，只在检索完成后作为 `SYNONYMY_AND_HISTORY` 注入对应目标名称的 prompt。

## 2. 数据与输出结构

### 2.1 Region

`MarkdownRegion` 至少包含：

```json
{
  "document_id": "string",
  "source_path": "string",
  "start_char": 0,
  "end_char": 0,
  "text": "selected markdown region text"
}
```

### 2.2 Chunk

新 Chunk 继续复用 `powerpaleontology_core.Chunk`，但必须满足：

1. `chunk_id` 稳定且按阅读顺序编号。
2. 一个 chunk 的 `block_ids` 只包含一个 block id。
3. `section` 初始值来自最近的前置 heading。
4. `heading` chunk 的 `section` 和 `text` 完全相同。
5. `table`、`text`、`list`、`code` block 都各自成为一个 chunk；`figure` block 不生成 chunk。
6. 不因为超过长度而二次切分。

### 2.3 TaxonMention

新增或调整 mention 模型时，字段必须包含：

```json
{
  "mention_id": "string",
  "document_id": "string",
  "chunk_id": "string",
  "chunk_seq": 0,
  "verbatim_name": "Eumorphotis sp. cf. E. multiformis",
  "scientific_name": "Eumorphotis multiformis",
  "taxon_level": "open_nomenclature",
  "is_anchor": true,
  "sentence_text": "exact sentence containing the mention",
  "char_start": 0,
  "char_end": 0
}
```

每个 `scientific_name` 只允许有一个 anchor mention 用于生成 scope。同一 chunk 内如果多个自然句提到同一目标，chunk 级 mention 索引只记录一次 `chunk_id`；完整 mention 记录可以保留多个字符区间。

### 2.4 SynonymyHistoryItem

新增结构：

```json
{
  "item_id": "string",
  "owner_scientific_name": "string",
  "owner_verbatim_name": "string",
  "chunk_id": "string",
  "verbatim_text": "exact source text",
  "char_start": 0,
  "char_end": 0,
  "kind": "synonymy_or_history"
}
```

`owner_scientific_name` 必须等于某个目标 mention 的 `scientific_name`。找不到 owner 的 synonymy/history item 必须丢弃并写入 warning，不得静默归属到其他类群。

synonymy/history 的 `char_start` 和 `char_end` 同样是其 `chunk_id` 对应 chunk 文本内的左闭右开字符下标。

### 2.5 Scope

新增或调整 scope 模型时，字段必须包含：

```json
{
  "scope_id": "string",
  "document_id": "string",
  "target_verbatim_name": "string",
  "target_scientific_name": "string",
  "target_chunk_id": "string",
  "chunk_ids": ["chunk-id-1", "chunk-id-2"],
  "anchor_mention_id": "string",
  "chunk_seq_start": 0,
  "chunk_seq_end": 0,
  "end_reason": "next_target_or_next_heading"
}
```

一个 `scientific_name` 只能有一个 scope。scope 不按“包含目标名的 chunk 全部合并”构建，只按该名称的 anchor mention 和下一个 `scientific_name` anchor mention 之间的连续 chunk 区间构建。

### 2.6 EvidencePack

新的 prompt 输入只允许五个区：

```text
TARGET_TAXON
DIRECT_EVIDENCE
SCOPE_CONTEXT
COMPARISON_EVIDENCE
SYNONYMY_AND_HISTORY
```

`DIRECT_EVIDENCE`、`SCOPE_CONTEXT` 和 `COMPARISON_EVIDENCE` 来自 scope 内 chunk 检索与 mention 归属规则。  
`SYNONYMY_AND_HISTORY` 来自识别阶段保存的 synonymy/history item，不属于 chunk 检索结果。

## 3. 正文区间选择

### 3.1 区间规则

从 Markdown block 序列中选择满足以下规则的连续区间：

1. 找到第一个规范化后等于 `introduction` 的 heading。
2. 区间从该 heading 的下一个规范化 heading 开始。
3. `Introduction` heading 本身不进入正文区间。
4. 区间在第一个规范化后为 `references` 或 `reference` 的 heading 前结束。
5. `References` / `Reference` heading 本身不进入正文区间。
6. 两个边界 heading 之间的所有 heading、text、figure、table、list、code block 都保留在正文区间选择结果中；后续 chunk 生成阶段跳过 `figure` block。

heading 规范化规则：

1. 去除首尾空白。
2. 转小写。
3. 压缩连续空白为单个空格。

### 3.2 区间校验

如果找不到 `Introduction` 或 `References` / `Reference`，必须抛出明确异常：

```text
Markdown body region is invalid: missing Introduction heading
Markdown body region is invalid: missing References heading
```

如果区间内没有可生成 chunk 的 block，也必须抛出明确异常，不得回退到全文。

## 4. Markdown block 与 chunk 生成

### 4.1 公开 Markdown block 解析

在 MinerU parser 中提供公开函数：

```python
def markdown_to_blocks(markdown: str, document_id: str, source_member: str) -> list[Block]
```

该函数内部复用 `_markdown_to_blocks()`，不得复制第二套解析逻辑。旧私有函数可以保留为兼容别名，但新代码必须调用公开函数。

### 4.2 单 block chunker

新增 `SingleBlockChunker`，并彻底删除 `SemanticBlockChunker`：

1. 输入：`ParsedDocument`。
2. `heading`、`table`、`text`、`list`、`code` block 各输出一个 chunk。
3. `figure` block 不输出 chunk，也不进入检索与抽取输入。
4. 不合并相邻 block。
5. 不按最大长度二次切分。
6. heading chunk 的 `section = text`。
7. 非 heading chunk 的初始 `section` 来自最近前置 heading。
8. `block_ids` 长度必须为 1。
9. chunk 按阅读顺序编号。

项目中不得保留 `SemanticBlockChunker` 类、其测试辅助、其配置专用逻辑或任何未调用的兼容包装。

### 4.3 Section 初始化

初始 section 规则：

```text
heading block:  section = heading text
text block:     section = current heading text
table block:    section = current heading text
list block:     section = current heading text
code block:     section = current heading text
```

在属种识别完成后，才允许把 mention section 合并进 chunk section。

## 5. GeoGPT 属种与 synonymy/history 识别

### 5.1 输入

GeoGPT 识别阶段的实际输入是第 3 节选出的正文区间经过第 4 节生成的带 `chunk_id` 的 chunk 列表或序列化 chunk 结构，而不是全文。

每个输入 item 至少包含：

1. `chunk_id`。
2. chunk 阅读顺序 `chunk_seq`。
3. chunk 类型 `block_type`。
4. chunk 文本 `text`。
5. chunk 关联的 page/bbox 溯源信息。

`figure` block 不生成 chunk，因此也不进入 GeoGPT 输入。

### 5.2 识别任务

GeoGPT 单次识别必须同时完成：

1. 找出文献正文中的目标属种名称。
2. 返回每个目标名称的原文逐字格式 `verbatim_name`。
3. 返回规范属种名 `scientific_name`。
4. 返回名称出现位置的 `chunk_id`、`char_start`、`char_end` 和所在自然句 `sentence_text`。
5. 同时识别每个目标名称下的 synonymy/history 文本。
6. synonymy/history 不得被识别为新的目标名称。

### 5.3 GeoGPT 输出 schema

GeoGPT 必须返回且只返回一个 JSON object：

```json
{
  "mentions": [
    {
      "verbatim_name": "string",
      "scientific_name": "string",
      "taxon_level": "genus|species|subspecies|variety|form|open_nomenclature",
      "chunk_id": "string",
      "is_anchor": true,
      "sentence_text": "string",
      "char_start": 0,
      "char_end": 0
    }
  ],
  "synonymy_and_history": [
    {
      "owner_scientific_name": "string",
      "chunk_id": "string",
      "verbatim_text": "string",
      "char_start": 0,
      "char_end": 0
    }
  ]
}
```

### 5.4 识别结果校验

每条 mention 和 synonymy/history item 必须满足：

1. `chunk_id` 必须存在于输入 chunk 索引中。
2. `char_start`、`char_end` 必须落在返回的 `chunk_id` 对应 chunk 文本范围内。
3. 区间切出的文本与模型返回的 `verbatim_name` 或 `verbatim_text` 完全一致。
4. 每个 `scientific_name` 必须有且只有一个 `is_anchor=true` 的 mention。
5. `synonymy_and_history[].owner_scientific_name` 必须出现在 `mentions[].scientific_name` 中。
6. 不满足校验的 item 必须丢弃，并写入 `recognition_warnings`。
7. 不得用模糊匹配修复越界、错误 chunk_id 或改写后的名称。

如果 GeoGPT 调用成功但返回 0 个目标 mention，流程不得把它伪装成抽取成功。必须在日志和最终报告中输出明确提醒，例如 `No target taxa recognized; inspect source file: <source_file_path>`，并给出源 PDF 的实际文件地址；随后仍写出报告。

### 5.5 GeoGPT few-shot prompt 要求

识别 prompt 必须包含明确的 few-shot，示例至少覆盖：

1. 正式目标标题，例如 `Claraia concentrica (Yabe, 1928)`，应识别为目标 mention。
2. 开放命名目标，例如 `Eumorphotis sp. cf. E. multiformis`，应保留原文格式并识别为目标 mention。
3. synonymy/history 列表行，例如旧属名、旧组合、作者、页码、图版信息，应归入所属目标的 `synonymy_and_history`，不得识别为新的目标。
4. 同一段中出现 `Pseudomonotis (Claraia) griesbachi var. concentrica` 和 `Claraia concentrica` 时，若前者属于后者的历史异名，前者不得成为独立目标。

prompt 必须明确：

1. `verbatim_name` 必须逐字复制原文。
2. `scientific_name` 是规范化属种名，用于后续标记。
3. synonymy/history 只属于一个明确 owner。
4. owner 不明确时必须不输出该 item。

## 6. Mention 定位与 section 合并

### 6.1 Mention 定位

用识别返回的字符区间把 mention 映射到 chunk：

1. 校验模型返回的 `chunk_id` 存在。
2. 校验 `char_start`、`char_end` 都在该 chunk 文本范围内。
3. 用该 chunk 内的自然句边界提取 `sentence_text`。
4. 校验 `verbatim_name` 出现在该自然句中。
5. 同一 chunk 内有多个自然句提到同一目标时，chunk 级 mention 索引只记录一次 `chunk_id`。

自然句切分只允许按现有句子边界规则处理，不得为了造句而拆分缩写、图版号或坐标。

### 6.2 Mention section

识别完成后，根据 chunk 内的目标 mention 更新 section：

1. 如果 chunk 没有 mention，保持原 heading section。
2. 如果 chunk 有 mention，section 追加目标名称。
3. 如果 heading 和目标 mention 在同一 chunk，合并为一个 section。
4. 如果同一 chunk 有多个目标 mention，按阅读顺序合并多个名称。

section 命名格式固定为：

```text
{heading} :: {verbatim_name_1} :: {verbatim_name_2}
```

若 heading 为空，则使用：

```text
{verbatim_name_1} :: {verbatim_name_2}
```

### 6.3 禁止事项

1. 不得把 synonymy/history 写入 chunk section。
2. 不得把 synonymy/history 作为 chunk text。
3. 不得使用本地 PBDB 字典重新补充或过滤 GeoGPT 识别结果。

### 6.4 Anchor mention 与 comparison mention

每个 `scientific_name` 必须选择一个 anchor mention：

1. anchor mention 用于确定该名称唯一 scope 的起点。
2. anchor mention 必须由 GeoGPT 在识别输出中显式标记 `is_anchor=true`。
3. 如果同一 `scientific_name` 返回多个 mention，只能有一个 `is_anchor=true`。
4. 如果没有 anchor，或 anchor 数量不为 1，识别校验必须失败。

未作为 anchor 的目标 mention 不产生新的 scope。若它所在的 chunk 落在另一个 `scientific_name` 的 scope 内，必须作为该 scope 的 `COMPARISON_EVIDENCE` 来源。

## 7. Scope 构建

### 7.1 Scope 边界

scope 按每个 `scientific_name` 的 anchor mention 在正文中的阅读顺序构建：

1. 当前 scope 从包含当前 `scientific_name` anchor mention 的 chunk 开始。
2. 如果存在下一个 `scientific_name` anchor mention，scope 在包含下一个 anchor mention 的 chunk 前结束。
3. 如果当前名称是最后一个 anchor，scope 在下一个 heading chunk 前结束。
4. 如果最后一个 anchor 后面没有 heading，scope 到正文区间最后一个 chunk 结束。
5. 不使用“mention 前后 2 个 chunk”的扩展窗口。
6. 不使用 `context_radius`。
7. 不把所有包含目标名的 chunk 聚合为同一个 scope。
8. 出现在其他目标 scope 中的非 anchor 目标 mention 只用于生成该 scope 的 `COMPARISON_EVIDENCE`，不改变 scope 边界。

如果多个不同 `scientific_name` 的 anchor mention 出现在同一个 chunk 中，按上述边界规则处理：前一个目标生成的 scope 为空，该目标按失败语义跳过并写 warning；不得自动扩展 scope 或合并多个 scope。

### 7.2 Scope 去重

1. 每个 `scientific_name` 只能对应一个 scope。
2. 同一 chunk 中多个自然句提到同一 anchor 目标时，scope 的 `target_chunk_id` 只记录一次该 chunk。
3. 同名非 anchor mention 不得生成第二个 scope。
4. 如果两个候选 scope 的 `scientific_name` 相同，必须保留一个；不得返回多个同名 scope。

### 7.3 Scope 排序

scope 必须按以下顺序排序：

1. `chunk_seq_start`。
2. `chunk_seq_end`。
3. `target_scientific_name`。
4. `scope_id`。

## 8. 混合检索与证据分区

### 8.1 检索范围

检索只在单个 scope 的 chunk 集合内进行。

禁止跨 scope、跨目标或跨正文区间检索。

### 8.2 DIRECT_EVIDENCE

先在 scope 内做字段标签匹配。匹配范围和位置必须同时满足以下限制：

1. 只允许扫描 `heading` chunk 和 `text` chunk；不得在 table、list、code 或其他 chunk 类型中生成 `DIRECT_EVIDENCE`。
2. heading 匹配只允许命中 heading 文本首部。
3. text 匹配只允许命中自然句首部；自然句首部是指去除句首空白后从句子第一个字符开始的匹配，不得在句中做普通子串匹配。
4. 匹配必须大小写不敏感，但 `matched_label` 保留原文写法。

匹配规则按 schema 来源分为两类：

1. `TAXONOMIC_RANKS`：直接使用 schema 中的属性名称在 heading 或句首做大小写不敏感匹配，不做同义词扩展。
2. `DESCRIPTION_FIELDS`：不能假设原文标题或句首标签与 schema 属性名完全相同，必须使用集中定义的 `DESCRIPTION_LABEL_ALIASES` 做精确别名匹配；必要时为该字段增加受控正则 `DESCRIPTION_LABEL_REGEX`，但正则仍只能锚定 heading 或句首。每个 `DESCRIPTION_FIELDS` 属性都必须有对应的匹配定义，不允许用大模型自由猜测属性标签。

所有标签匹配必须大小写不敏感。命中时必须同时保存 schema 字段名和原文实际命中的标签；原文标签不得被改写或丢弃。匹配规则只用于判定 evidence role，不修改 chunk text。

`DESCRIPTION_LABEL_ALIASES` 至少必须覆盖以下示例映射：

```text
description -> description, descriptive remarks, description and remarks
remarks -> remarks, remark
comparisons -> comparison, comparisons
occurrence -> occurrence, occurrence and age
```

实现时必须为 `type_species`、`type_material`、`type_locality`、`type_horizon`、`etymology`、`material`、`diagnosis`、`dimensions`、`internal_morphology`、`shell_microstructure`、`stratigraphic_and_geographic_range` 补齐各自的别名或受控正则定义，不得让任何 `DESCRIPTION_FIELDS` 属性缺失匹配定义。

`DIRECT_EVIDENCE` 不可强制生成。scope 中没有命中某个属性标签时，该属性不得输出伪造或空的 `DIRECT_EVIDENCE`；这个状态是合法状态，后续按 8.3 用 `SCOPE_CONTEXT` 补充，并按 8.4 由 `COMPARISON_EVIDENCE` 补充。任何字段缺少 `DIRECT_EVIDENCE` 都不得导致流程失败。

命中标签的 chunk 生成 `DIRECT_EVIDENCE`。

`DIRECT_EVIDENCE` 必须保留：

1. `chunk_id`。
2. `unit_id`。
3. `matched_field`。
4. `matched_label`。
5. 原文文本。
6. 原文 bbox 和 page span。

`matched_field` 必须保存 schema 属性名，例如 `description`。`matched_label` 必须保存原文实际命中的标签，例如 `Descriptive remarks`。

### 8.3 SCOPE_CONTEXT

如果某个字段没有 `DIRECT_EVIDENCE`，或已有 `DIRECT_EVIDENCE` 但证据不足以支撑该字段，则用 BM25 + 向量相似度的混合检索补充该字段。

补充结果标记为 `SCOPE_CONTEXT`。

某字段没有 `DIRECT_EVIDENCE` 不是错误。若混合检索也没有可用结果，该字段保持为空或 null，并保留检索过程可追踪的空状态；不得为了填充字段而造出证据。

`SCOPE_CONTEXT` 必须保留与 `DIRECT_EVIDENCE` 相同的溯源字段，并额外记录 `retrieval_score`。

### 8.4 COMPARISON_EVIDENCE

如果一个 chunk 内存在两个或更多不同 `scientific_name` 的目标 mention，该 chunk 在当前 scope 中记为 `COMPARISON_EVIDENCE`。

同时，如果一个非 anchor 目标 mention 出现在另一个 `scientific_name` 的 scope 内，该 mention 所在 chunk 在后者 scope 中也记为 `COMPARISON_EVIDENCE`。

`COMPARISON_EVIDENCE` 必须保留完整溯源信息，并记录：

1. 当前 scope 的 `target_scientific_name`。
2. 其他目标名称列表。
3. `mention_id` 或 `mention_ids`。
4. `chunk_id` 和原文区间。

### 8.5 删除旧角色

新管道必须删除以下角色和 prompt 分区：

```text
AMBIGUOUS_CONTEXT
ambiguous_context
taxon_fallback
```

检索生成的内部角色只有：

```text
direct
scope_context
comparison
```

注入角色另有 `SYNONYMY_AND_HISTORY`；它不参与检索，只在构建 prompt 的 evidence pack 时注入。

prompt 分区仍然固定为 `TARGET_TAXON`、`DIRECT_EVIDENCE`、`SCOPE_CONTEXT`、`COMPARISON_EVIDENCE` 和 `SYNONYMY_AND_HISTORY`。

### 8.6 SYNONYMY_AND_HISTORY

`SYNONYMY_AND_HISTORY` 不参与 BM25 或向量检索。

构建 evidence pack 时，把属于当前 `target_scientific_name` 的 synonymy/history item 原文插入该区。

每条 item 必须保留：

1. `item_id`。
2. `verbatim_text`。
3. `owner_scientific_name`。
4. 来源 `chunk_id`。
5. 来源字符区间。

不得改写、翻译或截断 `verbatim_text`。

### 8.7 reranker

新管道不使用现有 `ChunkReranker`。

`DIRECT_EVIDENCE` 排在 `SCOPE_CONTEXT` 前，`COMPARISON_EVIDENCE` 排在其后；同区内部按 chunk 阅读顺序排序。

## 9. Gemini 最终抽取

### 9.1 新增 Gemini adapter

新增 `packages/gemini_adapter`，用于最终抽取总结。

必须包含：

1. `GeminiConfig`。
2. `GeminiHTTPAdapter`。
3. `GeminiError` 系列异常。

配置通过环境变量读取：

```text
GEMINI_API_KEY
GEMINI_MODEL
GEMINI_TIMEOUT_SECONDS
```

不得把 API key 写入代码、文档或输出文件。

### 9.2 Gemini 调用规则

1. 使用 Google Gemini REST API。
2. 输入为完整 prompt 字符串。
3. 输出必须解析为一个 JSON object。
4. API key 只能通过请求头或官方要求的位置传递。
5. 网络超时、5xx 和可重试错误必须重试。
6. 不可重试的 4xx 必须直接失败。
7. 空响应或非 JSON 响应必须抛出明确异常。

### 9.3 抽取范围

Gemini 只做最终字段抽取，不做属种发现。

属种发现和 synonymy/history 识别仍由 GeoGPT 完成。

### 9.4 输出模型

Gemini 输出继续使用现有 `TaxonExtraction` 结构：

```json
{
  "record": {},
  "evidence": {}
}
```

必须继续保留 `record.scientific_name`。

### 9.5 抽取目标

`TARGET_TAXON` 使用原文逐字名称 `verbatim_name`，例如：

```text
Eumorphotis sp. cf. E. multiformis
```

不得把 `TARGET_TAXON` 改写成规范化形式。

mention/scope 分组继续使用 `scientific_name`。

## 10. Prompt 规则

### 10.1 Prompt 结构

最终抽取 prompt 只允许以下结构：

```text
TARGET_TAXON
DIRECT_EVIDENCE
SCOPE_CONTEXT
COMPARISON_EVIDENCE
SYNONYMY_AND_HISTORY
OUTPUT_RULES
```

### 10.2 必须删除的 prompt 内容

删除所有与以下内容相关的说明、规则和示例：

```text
AMBIGUOUS_CONTEXT
ambiguous attribution
```

### 10.3 新增 prompt 规则

prompt 必须明确：

1. 只使用提供的 evidence。
2. 每个非空字段必须引用 evidence。
3. `quote` 必须逐字复制 evidence 中的原文。
4. `COMPARISON_EVIDENCE` 只能用于比较字段或明确说明多个目标名称关系的字段。
5. `SYNONYMY_AND_HISTORY` 只能用于 `record.synonymy` 或明确的命名历史字段。
6. `SCOPE_CONTEXT` 只有在能明确归属到 `TARGET_TAXON` 时才能使用。
7. 无法归属时字段必须为 null。
8. 输出必须是一个 JSON object。
9. 不得输出解释、Markdown、confidence 或额外字段。

prompt 不得超过 300 行。禁止添加本方案没有要求的新规则。

## 11. scripts 解耦

### 11.1 目标结构

`scripts/` 重构为以下单步骤模块：

```text
scripts/main.py
scripts/common.py
scripts/parse_document.py
scripts/select_body_region.py
scripts/build_chunks.py
scripts/recognize_taxa.py
scripts/locate_mentions.py
scripts/build_scopes.py
scripts/retrieve_evidence.py
scripts/extract_taxa.py
scripts/write_report.py
```

每个文件只执行一个步骤：

| 文件 | 唯一职责 |
| --- | --- |
| `main.py` | 顺序调度全流程，提供 `--debug`、dry-run 和阶段输出 |
| `common.py` | 加载 env、JSON 读写、路径解析、异常包装 |
| `parse_document.py` | PDF -> Markdown -> ParsedDocument/Blocks |
| `select_body_region.py` | 选择 Introduction 后到 References 前的正文区间 |
| `build_chunks.py` | Block -> 单 block Chunk |
| `recognize_taxa.py` | GeoGPT 识别目标、位置和 synonymy/history |
| `locate_mentions.py` | 校验识别结果并映射到 chunk、自然句和 section |
| `build_scopes.py` | 每个 scientific_name 的 anchor mention -> 唯一 scope |
| `retrieve_evidence.py` | scope 内 DIRECT/SCOPE_CONTEXT/COMPARISON 检索并注入 synonymy/history |
| `extract_taxa.py` | Gemini 最终字段抽取 |
| `write_report.py` | 汇总阶段产物并写出最终报告 |

### 11.2 main.py 行为

`main.py` 必须按固定顺序执行：

```text
parse_document
select_body_region
build_chunks
recognize_taxa
locate_mentions
build_scopes
retrieve_evidence
extract_taxa
write_report
```

必须支持：

```bash
python -m scripts.main --pdf data/1.pdf --debug
python -m scripts.main --pdf data/1.pdf --dry-run
```

`--debug` 时每个阶段写出中间 JSON，目录默认为：

```text
data/output/debug/
```

`--dry-run` 只执行到 evidence pack，不调用 Gemini，仅用于确认管道没有明显报错；它不作为功能验收。

功能验收必须使用 `--debug` 执行完整流程并生成最终报告。

### 11.3 旧脚本处理

以下旧入口在新管道完成后必须删除，不得保留薄封装或重复实现：

```text
scripts/discover_taxa.py
scripts/evaluate_extraction.py
scripts/run_full_document_extraction.py
scripts/run_hybrid_retrieval.py
scripts/run_pdf_to_chroma.py
scripts/run_retrieval.py
```

不得保留两套实现相同步骤的脚本。

与 PBDB 字典发现相关的代码、CSV 加载函数、GSS 关系加载函数、字典路径常量、字典参数和相关帮助文本必须全部删除。

## 12. 清理

### 12.1 data/output

实现完成后删除：

```text
data/output/
```

目录本身可以保留为空目录，也可以由程序按需创建。

不得删除：

```text
data/1.md
data/1.pdf
data/1.pdf.extracted.txt
data/1.pdf.systematic.txt
data/1.md.chunk_preview.md
```

### 12.2 tests

删除 `tests/` 下所有 Python 文件，包括：

```text
tests/__init__.py
tests/test_*.py
```

`tests/README.md` 是否保留由用户后续决定；本次不得新增测试文件。

## 13. 实施顺序

实现必须按以下顺序提交，不得跳步：

### Step 1: 公开 Markdown block 解析

1. 将 `_markdown_to_blocks()` 暴露为 `markdown_to_blocks()`。
2. 不改变解析规则。
3. 不新增独立 Markdown 解析器。

### Step 2: 实现正文区间选择

1. 新增正文区间选择函数。
2. 区间从 Introduction 的下一个规范化 heading 开始。
3. 区间在 References/Reference heading 前结束。
4. 输出中间 JSON。

### Step 3: 实现单 block chunker

1. 新增 `SingleBlockChunker`。
2. `heading`、`table`、`text`、`list`、`code` 一 block 一 chunk。
3. `figure` block 不生成 chunk。
4. 不合并、不二次切分。
5. 初始化 heading section。
6. 删除 `SemanticBlockChunker` 及其所有调用。

### Step 4: 实现 GeoGPT 识别 prompt 和输出 schema

1. 输入正文区间内带 `chunk_id` 的 chunk 列表或序列化 chunk 结构。
2. 新增识别 prompt。
3. 输出 mentions 和 synonymy/history。
4. 输出并校验 `chunk_id`、字符区间、anchor 标记和 owner。
5. 记录识别 warning；GeoGPT 成功返回 0 个目标时写入源文件提醒。

### Step 5: 实现 mention 定位与 section 合并

1. `chunk_id` 与字符区间共同映射到 chunk。
2. 提取所在自然句。
3. 同 chunk 同目标去重 chunk id。
4. 按 `heading :: verbatim_name` 合并 section。

### Step 6: 实现 scope 构建

1. 删除 context radius 逻辑。
2. 每个 `scientific_name` 只生成一个 scope。
3. 从当前 anchor 目标到下一个 anchor 目标之间生成 scope。
4. 最后一个 anchor 目标到下一个 heading 前。
5. 输出 scope 中间 JSON。

### Step 7: 重写证据检索

1. 新增集中定义的 `DESCRIPTION_LABEL_ALIASES`，必要时新增每个字段的 `DESCRIPTION_LABEL_REGEX`。
2. 只在 heading 和 text chunk 中匹配，且只允许命中 heading 或自然句首部。
3. `TAXONOMIC_RANKS` 使用 schema 属性名直接匹配；`DESCRIPTION_FIELDS` 使用别名或受控正则匹配。
4. scope 内先做字段标签匹配生成 `DIRECT_EVIDENCE`，命中记录必须包含 schema `matched_field` 和原文 `matched_label`。
5. `DIRECT_EVIDENCE` 不强制存在；没有命中时进入混合检索补充。
6. 证据不足或缺失时用 BM25 + vector 补充生成 `SCOPE_CONTEXT`。
7. 生成 `COMPARISON_EVIDENCE`。
8. 注入 `SYNONYMY_AND_HISTORY`。
9. 删除 ambiguous 和 taxon fallback。

### Step 8: 实现 Gemini adapter

1. 新增配置、HTTP client、异常和重试。
2. API key 从环境变量读取。
3. 不影响 GeoGPT adapter。

### Step 9: 重写抽取 prompt

1. 使用五区结构。
2. 删除 ambiguous。
3. 保持输出为 `TaxonExtraction`。
4. 保留 `record.scientific_name`。

### Step 10: 重构 scripts

1. 建立单步骤模块。
2. 实现 `scripts/main.py`。
3. 删除旧脚本入口。
4. 更新 `scripts/README.md`。

### Step 11: 清理输出与测试

1. 删除 `data/output/` 内容。
2. 删除 `tests/` 下所有 Python 文件。
3. 删除无用代码、未调用函数、变量、类、常量和数据结构。
4. 先执行 dry-run，确认代码没有明显报错。
5. 再执行最终 PDF 全流程 `scripts/main.py --debug` 验证，流程必须运行到最终报告。

## 14. 验收标准

### 14.1 功能验收

只能使用 `data/1.pdf` 通过 MinerU 解析出的 Markdown 运行 `scripts/main.py --debug` 进行功能验收；不得使用 `data/1.md` 作为功能验收输入。

1. 全流程必须从 PDF 解析开始并畅通运行到最终报告。
2. 正文区间必须从 Introduction 的下一个规范化 heading 开始。
3. 正文区间必须在 References/Reference heading 前结束。
4. 正文区间不得包含 title、abstract、acknowledgements、references。
5. 每个 text/list/table/code block 生成且只生成一个 chunk。
6. `figure` block 不生成正文 chunk。
7. `heading` chunk 的 section 和 text 相同。
8. 属种识别不再读取 PBDB 字典。
9. GeoGPT 输出的每个 mention 必须包含 `chunk_id`、`char_start`、`char_end` 和 `is_anchor`。
10. 每个 `scientific_name` 只能生成一个 scope。
11. `Eumorphotis sp. cf. E. multiformis` 在最终目标展示中保持原样。
12. mention/scope 标记可以使用 `Eumorphotis multiformis`。
13. 最终记录继续包含 `record.scientific_name`。
14. synonymy/history 不作为 chunk text 或 section。
15. prompt 中必须存在 `DIRECT_EVIDENCE`、`SCOPE_CONTEXT`、`COMPARISON_EVIDENCE` 和 `SYNONYMY_AND_HISTORY`。
16. prompt 中不存在 `AMBIGUOUS_CONTEXT`。
17. 最终抽取调用 Gemini，不调用 GeoGPT。
18. `scripts/` 中没有重复实现同一流程的旧入口。
19. `data/output/` 被清空后再由验收运行生成新的报告。
20. `tests/` 下没有 Python 文件。
21. 项目中不存在无用代码、未调用函数、变量、类、常量或数据结构。
22. `Descriptive remarks` 能通过 `DESCRIPTION_LABEL_ALIASES` 或受控正则映射到 schema 字段 `description`，且 evidence 保留原文标签。
23. scope 中某属性没有标签命中时，该属性没有 `DIRECT_EVIDENCE` 是合法结果；流程不得因此失败或生成伪造证据。
24. 缺少 `DIRECT_EVIDENCE` 的属性由 `SCOPE_CONTEXT` 补充；跨目标相关片段由 `COMPARISON_EVIDENCE` 补充；仍无证据时字段保持空或 null。

### 14.2 结构验收

以 `data/1.pdf` 的 MinerU Markdown 为例：

1. 每个 block 的 `block_ids` 长度为 1。
2. chunk 最长不得超过一个 block 的原始长度。
3. 不得出现 base64 图片文本被当作正文 chunk。
4. 每个 scope 的 `scientific_name` 在 scope 报告中唯一。
5. 所有 scope 必须由 anchor mention 边界推导，而不是由包含目标名的全部 chunk 聚合。

### 14.3 失败语义

1. 正文区间缺失：流程停止。
2. GeoGPT 识别失败：流程停止，写出识别错误。
3. mention 偏移无效：丢弃该 item，并写 warning。
4. synonymy/history owner 无效：丢弃该 item，并写 warning。
5. scope 为空：该目标跳过并写 warning。
6. anchor mention 缺失或重复：流程停止。
7. Gemini 抽取失败：仅该目标失败，流程继续。
8. 报告必须保留失败原因，不得把失败伪装成空结果。
9. GeoGPT 成功返回 0 个目标：流程继续写出报告，报告和日志必须提醒检查源 PDF 并给出实际文件地址。

## 15. 禁止自由发挥

1. 不得新增 Gold annotation、evaluation、human review、checkpoint、resume、reranker 或批量并发功能。
2. 不得恢复 PBDB 字典匹配。
3. 不得把 synonymy/history 当作目标 mention。
4. 不得把 `Eumorphotis sp. cf. E. multiformis` 自动改写成 `Eumorphotis multiformis` 后再作为抽取目标。
5. 不得在 prompt 中新增本方案未要求的角色。
6. 不得删除或保留为可选路径的旧 `COMPARISON_EVIDENCE`；它是必需角色。
7. 不得保留旧的 `AMBIGUOUS_CONTEXT` 或 `taxon_fallback`。
8. 不得把最终抽取从 Gemini 改回 GeoGPT。
9. 不得新增测试文件。
10. 不得删除方案明确要求保留的输入数据。
11. 不得修改与本方案无关的 UI、API、worker 或部署文件。
