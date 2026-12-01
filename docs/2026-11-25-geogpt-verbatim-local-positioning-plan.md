# GeoGPT 识别目标与本地精确定位改造方案

核心原则是：GeoGPT 只负责识别目标和给出原文中完全一致的 `verbatim_name`，不再让它给位置；本地用 `verbatim_name` 回到 chunks 中做确定性匹配，并重新计算 `chunk_id`、`char_start`、`char_end` 和自然句。

## 1. 目标数据结构变化

改造“目标记录”结构，而不是继续把每个识别结果当成 mention。

建议结构：

```json
{
  "targets": [
    {
      "scientific_name": "Eumorphotis multiformis",
      "taxon_level": "open_nomenclature",
      "verbatim_name": "Eumorphotis sp. cf. E. multiformis Bittner",
    },
    {
      "scientific_name": "Claraia intermedia multistriata",
      "taxon_level": "subspecies",
      "verbatim_name": "Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966",
    }
  ],
  "synonymy_and_history": []
}
```

字段含义：

- `scientific_name`：规范目标名，不带命名者和年份。
- `verbatim_name`：原文中的完整目标名出现形式，要求与 chunk 文本完全一致。

不再返回 `chunk_id`。
不再返回 `char_start`、`char_end`。
不再返回 `sentence_text`。
不再要求模型返回 mention 级位置。

`TaxonMention` 可以保留为“本地定位完成后的最终结构”。它仍然会有 `chunk_id`、`char_start`、`char_end`、`sentence_text`，但这些由本地匹配生成，不再由 GeoGPT 输出。

## 2. GeoGPT prompt 修改

识别 prompt 需要改成以下规则。

### 目标名规则

`verbatim_name` 必须满足：

- 与 chunk 文本中的原文完全一致。
- 不改写、不补全、不翻译、不规范化。
- 不包含 markdown 强调符号，除非 chunk 文本中确实存在这些符号。
- 不包含整句描述。
- 不包含页码、图版、图版号、图版说明。
- 不包含后续同物异名列表。
- 如果原文目标名后紧跟命名者或年份，则必须一起包含。

例如：

```text
Eumorphotis sp. cf. E. multiformis Bittner
```

而不是：

```text
Eumorphotis multiformis
```

再例如：

```text
Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966
```

而不是：

```text
Claraia intermedia multistriata
```

也不是：

```text
Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966, p. 102–104, pl. 2, figs. 1–6; Tamura, 1968, p. 81, pl. 11, figs. 15–17
```

### 重名合并规则

如果同一个 `scientific_name` 在 chunks 中多次出现或被多次识别，最终只保留一个目标记录。

合并规则建议如下：

- 以规范化后的 `scientific_name` 作为合并键。
- 以第一个 `verbatim_name`规范化后的scientific_name为主，其他后续的都合并到这一个。
- 记录 warning，例如 `duplicate_target_merged`。
- 合并后每个 `scientific_name` 只能有一个目标记录。

`scientific_name` 的规范化只用于合并，例如空白压缩和大小写折叠。`verbatim_name` 不做规范化，必须保持原文形式。

## 3. 识别解析与校验变化

当前解析层需要做这些调整。

### 删除这些校验

不再校验模型返回的：

- `chunk_id`
- `char_start`
- `char_end`
- `sentence_text`

因为这些字段不再出现在识别输出里。

因此可以删除对应的错误或 warning：

- `unknown_chunk_id`
- `offset_out_of_range`
- `verbatim_mismatch`
- `sentence_mismatch`

这些不再用于识别阶段。

### 保留或新增的校验

识别阶段仍然校验：

- `scientific_name` 非空。
- `verbatim_name` 非空。
- `taxon_level` 合法。
- 同一个 `scientific_name` 合并成一个目标记录。
- `verbatim_name` 不与 `scientific_name` 混淆。
- 同一个 `verbatim_name` 去重。

但此时不做位置校验，因为还没有进入本地定位阶段。

## 4. 本地定位逻辑修改

识别完成后，新增或重写本地定位步骤。

### 匹配方式

对每个目标记录：

1. 遍历正文 chunks。
2. 在 `chunk.text` 中查找 `verbatim_name`。
4. 匹配必须是精确字符串匹配。
5. 找到后计算：

```python
char_start = chunk.text.find(verbatim_name, search_from)
char_end = char_start + len(verbatim_name)
```

6. 记录对应的 `chunk_id` 和 `chunk_seq`。
7. 用现有的自然句切分逻辑计算所在 `sentence_text`。
8. 生成最终的 `TaxonMention`。

### 多次出现处理

如果同一个 `verbatim_name` 在多个 chunk 或同一个 chunk 中出现多次：

- 每个出现位置都生成一个 `TaxonMention`。
- 同一个目标名只选择一个 anchor mention。
- 建议 anchor 选择规则为：按 chunk 阅读顺序，选择该目标 `verbatim_name` 的第一个精确匹配。
- 其他出现位置的 `is_anchor` 设为 `false`。

这样 scope 构建仍然可以继续使用现有逻辑：每个 `scientific_name` 一个 anchor，一个 scope。

### 找不到时处理

如果某个 `verbatim_name` 在所有 chunks 中都找不到：

- 不做模糊匹配。
- 不猜测位置。
- 写入 warning，例如：

```text
verbatim_name_not_found
```

- 该目标不进入后续 scope 构建。

这是为了保证只有能精确定位的目标才参与 scope 划分。

## 5. Scope 构建影响

`TaxonScope` 本身不需要改。

因为本地定位完成后，`TaxonMention` 仍然具备：

- `chunk_id`
- `chunk_seq`
- `char_start`
- `char_end`
- `is_anchor`
- `scientific_name`
- `verbatim_name`

所以 scope 继续按现有规则构建：

- 每个 `scientific_name` 只有一个 anchor。
- 当前目标从 anchor 所在 chunk 开始。
- 到下一个目标 anchor 前结束。
- 最后一个目标到下一个 heading 前结束。
- 不使用前后扩展窗口。

也就是说，scope 逻辑可以保持不变，只是它的输入从“模型返回的位置”变成“本地精确定位后的位置”。

## 6. 后续证据检索影响

证据检索基本不需要改。

因为 `ChunkEvidenceUnit` 依赖的仍然是定位后的 mention 数据：

- `mention_id`
- `chunk_id`
- `chunk_seq`
- `char_start`
- `char_end`
- `scientific_name`

这些在本地定位完成后仍然存在。

需要保留的证据能力：

- `DIRECT_EVIDENCE`
- `SCOPE_CONTEXT`
- `COMPARISON_EVIDENCE`
- `SYNONYMY_AND_HISTORY`
- comparison 单元中的 `mention_char_spans`

这些都可以继续工作。

## 7. 需要特别确认的一点

但当前 `SynonymyHistoryItem` 仍然要求：

- `chunk_id`
- `char_start`
- `char_end`
- `verbatim_text`

我建议这次先不改 synonymy/history，只改目标 mention。否则改动范围会扩大。

如果你想保持一致，也可以后续再做第二步：让 GeoGPT 只返回 synonymy/history 的 `verbatim_text`，本地再回 chunks 匹配位置。但那应该作为另一个明确改动。

## 8. 修改涉及的主要文件

后续真正修改时会涉及这些位置：

- `taxon_recognition.py`
  - 调整识别 prompt。
  - 新增目标记录结构。
  - 调整解析逻辑。
  - 删除 mention 位置校验。
- `mention_location.py`
  - 不再依赖模型返回的 `chunk_id` 和字符区间。
  - 改为在 chunks 中精确匹配 `verbatim_name`。
  - 重新计算位置和自然句。
  - 生成最终 `TaxonMention`。
- `scripts/recognize_taxa.py`
  - 保持分批调用。
  - 调整 batch 结果合并字段，从 `mentions` 改为 `targets`。
- `taxon_scope.py`
  - 原则上不改，或只做很小的适配。
- `evidence_retrieval.py`
  - 原则上不改，继续消费定位后的 mention。

## 9. 验证方式

实现后建议按以下顺序验证：

```powershell
python -m compileall -q packages scripts
```

dry-run：

```powershell
python -m scripts.main --pdf data/1.pdf --dry-run
```

检查识别结果中：

- `verbatim_name` 是否与 chunk 原文完全一致。
- 目标数量是否明显增加。
- 同名目标是否合并。

检查定位结果中：

- `chunk_id` 是否由本地生成。
- `char_start` / `char_end` 是否由本地生成。
- `sentence_text` 是否来自所在 chunk。

检查 scope：

- 每个 `scientific_name` 是否仍然只有一个 scope。

最后再跑：

```powershell
python -m scripts.main --pdf data/1.pdf --debug
```

## 结论

我建议按这个方向修改：GeoGPT 不再负责定位，只负责识别目标和返回原文一致的 `verbatim_name`；本地负责精确定位和生成最终 mention。这样能避免当前因为模型字符区间错误导致大量目标丢失的问题，同时保持 scope 划分所需的确定性位置。
