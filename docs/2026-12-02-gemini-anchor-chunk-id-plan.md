# Gemini anchor 与 chunk 定位修改方案

日期：2026-12-02

## 1. 背景与问题

当前 Gemini 识别阶段要求模型返回 `anchor_context.preceding_sentence` 和 `anchor_context.following_sentence`，本地 `locate_mentions()` 再用这两个句子做精确匹配。实际运行显示这种定位方式不稳定：

1. 模型可能把引言、材料清单、地层描述等普通段落中的类群名当成正式处理位置。例如 `Rhacothyas spitzbergensis` 和 `Solemya sp.` 在旧结果中被定位到前言/材料段，而不是后文的正式分类章节。
2. `anchor_context` 要求前后句逐字一致，但 PDF 解析、句子切分、换行、连字符和模型复述都会造成轻微差异。一旦不匹配，当前逻辑会回退到第一个精确匹配，导致锚点落在阅读顺序最早的普通段落。
3. 现在的目标合并以 `scientific_name` 为主，容易把 `Genus ?Nucula Lamarck, 1799` 和 `?Nucula sp.` 合并成同一个 `Nucula` 目标。这样即使两者都被识别，也只能保留一个 `is_anchor=true`。

## 2. 修改目标

1. 让 Gemini 直接返回正式处理位置所在的 `chunk_id`，由本地代码校验该 `chunk_id` 是否真实存在并包含 `verbatim_name`。
2. 删除 `anchor_context` 的请求、保存和验证逻辑。
3. 取消“回退到第一个精确匹配”的行为，改为在精确匹配候选中选择 `chunk.text` 最短的 chunk 作为锚点。
4. 修改目标合并规则，保证 genus 级目标与 species 级目标不会被合并。
5. 不新增 API 调用次数，仍然保持一次 Gemini Files 调用，避免提高 RPM 和 RPD 压力。
6. 正文区间选择优先使用 Systematics / Systematic Palaeontology 区间；只有找不到该类 heading 时才回退到现有 Introduction 方案。

## 3. Gemini 输入与输出

### 3.1 输入

继续把 `03_build_chunks.json` 对应的 chunk 列表作为一次 Gemini Files 请求的输入。每个 chunk 已经包含：

```json
{
  "chunk_id": "string",
  "chunk_seq": 0,
  "block_type": "heading|paragraph|...",
  "text": "string"
}
```

为了让模型选择锚点，`chunk_id` 必须继续保留在输入中。可以继续不向模型提供 `bbox`、`page_spans` 等无关字段，以降低输入 token。

### 3.2 新输出 schema

Gemini 目标识别输出改为：

```json
{
  "targets": [
    {
      "chunk_id": "string",
      "verbatim_name": "string",
      "scientific_name": "string",
      "taxon_level": "genus|subgenus|species|subspecies|variety|form"
    }
  ]
}
```

不再请求 `anchor_context`。也不再在提示词中写“禁止返回 chunk_id / page / char_start / char_end”。输出 schema 只声明 `chunk_id`，不声明页码或字符区间。

`chunk_id` 的含义必须严格约束为：包含该目标正式处理入口的 chunk，而不是任何普通提到该类群的位置。

### 3.3 锚点选择提示词

建议使用短规则加一个紧凑 few-shot，而不是多轮调用或多候选输出。原因是：

- RPM/RPD 由调用次数决定，继续一次调用即可，不增加压力；
- TPM 会因提示词增加少量 token，但删除 `anchor_context` 会减少输出 token；
- 短 few-shot 能明显降低模型把普通段落当锚点的概率，token 成本可控。

提示词需要加入以下语义：

```text
ANCHOR RULES
- chunk_id must identify the chunk that starts the formal treatment of the target.
- A formal treatment starts at a heading such as "Genus X", "X sp. nov.", "X cf. Y", "X aff. Y", or "X sp.", or at its first dedicated treatment block such as Type species, Type material, Material, Description, Remarks, Occurrence, or Measurements.
- Never use an introduction, abstract, faunal list, stratigraphic summary, palaeoecological discussion, figure caption, synonymy list, or ordinary discussion sentence as the anchor chunk.
- If a genus heading and an open-nomenclature species-level treatment both exist, return them as two separate targets.
```

再附一个不超过两行的示例：

```text
Example:
BAD anchor: introduction sentence "the most common invertebrates are Solemya sp."
GOOD anchor: dedicated treatment heading "Solemya sp. Fig. 6."
```

## 4. 目标识别与合并规则

### 4.1 新增 `anchor_chunk_id`

`TaxonRecognitionTarget` 增加：

```python
anchor_chunk_id: str
```

删除：

- `AnchorContext` 模型；
- `TaxonRecognitionTarget.anchor_context`；
- `_validated_target()` 中对 `anchor_context` 的验证；
- 序列化结果中的 `anchor_context`。

`_validated_target()` 改为验证：

1. `anchor_chunk_id` 是非空字符串；
2. `anchor_chunk_id` 存在于输入 `chunk_items`；
3. 该 chunk 的 `text` 中能精确找到 `verbatim_name`。

如果第 2 或第 3 条失败，不直接丢弃目标，而是进入第 5 节的本地短文本回退。

### 4.2 scientific_name 与 taxon_level 分离

为了避免 genus 和 species 合并，`scientific_name` 必须保留开放命名标记：

| 原文 | scientific_name | taxon_level |
| --- | --- | --- |
| `Genus ?Nucula Lamarck, 1799` | `?Nucula` | `genus` |
| `?Nucula sp.` | `?Nucula sp.` | `species` |
| `Genus Solemya Lamarck, 1818` | `Solemya` | `genus` |
| `Solemya sp. Fig. 6.` | `Solemya sp.` | `species` |

规则如下：

1. `Genus X ...` 的 `scientific_name` 是去掉 `Genus`、作者和年份后的属名。
2. `X sp.`、`X cf. Y`、`X aff. Y` 的 `scientific_name` 必须保留 `sp.`、`cf.` 或 `aff.`，并且 `taxon_level` 输出为 `species`。
3. 本地去重键从单独的 `scientific_name` 改为：

```python
target_key = (
    scientific_name.casefold(),
    taxon_level,
)
```

因此 `("Nucula", "genus")` 与 `("Nucula sp.", "species")` 是两个目标。

如果同一个 genus 级目标在多个 chunk 重复出现，仍然合并为一个 target，并保留模型给出的 `anchor_chunk_id`。species 级目标同理。

## 5. 本地锚点定位与回退

### 5.1 新定位顺序

`locate_mentions()` 的锚点选择改为以下顺序：

1. 先枚举 `verbatim_name` 在所有 chunk 中的精确匹配。
2. 如果 `anchor_chunk_id` 有效，并且该 chunk 中存在精确匹配，则只在该 chunk 内选择候选。
3. 如果该 chunk 内有多个匹配，按阅读顺序选择第一个作为 `is_anchor=true`，其余匹配保留为 `is_anchor=false`。
4. 如果 `anchor_chunk_id` 无效、不存在，或其中没有精确匹配，则不得回退到全文第一个匹配。
5. 改为在所有精确匹配候选中，选择 `chunk.text` 字符数最少的 chunk。
6. 如果最短文本有多个 chunk，依次使用以下 tie-breaker：
   - `block_type == "heading"` 优先；
   - `chunk_seq` 小者优先；
   - `char_start` 小者优先。

### 5.2 不再使用的逻辑

删除以下逻辑：

- `anchor_context.preceding_sentence` 匹配；
- `anchor_context.following_sentence` 匹配；
- `anchor_context_not_matched` warning；
- `anchor_context_ambiguous` warning；
- “上下文匹配失败后回退到第一个精确匹配”的行为。

`split_natural_sentences()` 和 `sentence_text` 仍需保留，因为 `TaxonMention.sentence_text` 还要记录 mention 所在自然句。

### 5.3 新 warning

使用以下 warning 替代旧 anchor context warning：

| code | 触发条件 |
| --- | --- |
| `anchor_chunk_id_not_found` | 模型返回的 `chunk_id` 不在输入 chunk 列表中 |
| `anchor_chunk_id_no_verbatim_match` | `chunk_id` 存在，但该 chunk 中找不到 `verbatim_name` |
| `anchor_selected_by_shortest_chunk` | 模型锚点无效，本地改用最短 chunk 文本选择 |

### 5.4 匹配失败语义

如果 `verbatim_name` 在任何 chunk 中都找不到，仍然写 `verbatim_name_not_found`，并且该目标不进入 scope 构建。

如果至少有一个精确匹配，则必须产生一个 `is_anchor=true`：

1. 优先使用有效模型 `chunk_id`；
2. 否则使用最短 `chunk.text`；
3. 绝不回退到第一个普通段落匹配。

## 6. 对旧示例的预期效果

以 `Solemya sp.` 为例：

1. Gemini 不应再把包含 `the most common invertebrates are the thyasirid bivalve Rhacothyas spitzbergensis ... Solemya sp. ...` 的长段落作为 anchor。
2. 正确返回应类似：

```json
{
  "chunk_id": "<Solemya sp. Fig. 6. 所在 chunk>",
  "verbatim_name": "Solemya sp.",
  "scientific_name": "Solemya sp.",
  "taxon_level": "species"
}
```

3. `Genus Solemya Lamarck, 1818` 如果作为独立正式目标，应返回：

```json
{
  "chunk_id": "<Genus Solemya ... 所在 chunk>",
  "verbatim_name": "Genus Solemya Lamarck, 1818",
  "scientific_name": "Solemya",
  "taxon_level": "genus"
}
```

4. 这两条记录的 `target_key` 不同，不能再合并。

## 7. 需要修改的文件

| 文件 | 修改 |
| --- | --- |
| `packages/pipeline/src/powerpaleontology_pipeline/channels/gemini_recognition.py` | 修改 prompt；删除 anchor context 说明；新增 anchor chunk 规则和 few-shot |
| `packages/extraction/src/powerpaleontology_extraction/taxon_recognition.py` | 删除 `AnchorContext`；新增/校验 `anchor_chunk_id`；修改合并键和 scientific_name 规则 |
| `packages/extraction/src/powerpaleontology_extraction/mention_location.py` | 删除 anchor context 匹配；实现 chunk_id 优先和最短 chunk 文本回退 |
| `packages/document/src/powerpaleontology_document/region.py` | 新增 Systematics 区间优先匹配；保留 Introduction 回退 |
| 相关测试 | 更新 target schema、锚点选择、genus/species 分离和无效 chunk_id 回退测试 |

## 8. Token 与 API 预算

1. 不增加调用次数：继续一次 Gemini Files 调用，RPM/RPD 不变。
2. 输入 token：提示词新增少量锚点规则和 one-shot；如需进一步压缩，可让上传文件只包含 `chunk_id`、`chunk_seq`、`block_type`、`text`，调试文件仍保存完整 chunk payload。
3. 输出 token：删除 `anchor_context` 的两个长句字段；新增 `chunk_id`，整体输出长度预计下降或基本持平。
4. 不做逐 chunk 请求、多候选请求或二次复核请求，避免触发 RPM/TPM/RPD。

## 9. 测试与验收标准

### 9.1 单元测试

至少覆盖以下场景：

1. Gemini 返回有效 `anchor_chunk_id` 时，本地选择该 chunk 内的匹配。
2. `anchor_chunk_id` 不存在时，不回退到第一个匹配，而是选择 `chunk.text` 最短的精确匹配。
3. `anchor_chunk_id` 存在但不含 `verbatim_name` 时，使用最短 chunk 文本回退，并写 `anchor_chunk_id_no_verbatim_match`。
4. `Genus ?Nucula Lamarck, 1799` 与 `?Nucula sp.` 生成两个 target。
5. `X sp.` 的 `taxon_level` 是 `species`，`scientific_name` 保留 `sp.`。
6. 旧输出中的 `anchor_context` 不再被解析为新数据结构。

### 9.2 真实文档验收

用当前 `6.pdf` 重新运行 Gemini 通道后检查：

1. `Solemya sp.` 的红色锚点不再落在前言材料段，而应落在 `Solemya sp. Fig. 6.` 所在正式处理位置。
2. `Genus ?Nucula ...` 与 `?Nucula sp.` 不再合并。
3. `anchor_context_not_matched` warning 数量为 0。
4. 不再出现“第一个精确匹配”导致的引言/材料清单锚点。
5. `04_recognize_taxa.json` 中每个 target 都有 `anchor_chunk_id`，且没有 `anchor_context`。

## 10. 明确不做的事情

1. 不把 GeoGPT 重新加入实体识别阶段。
2. 不新增 Gemini 多轮调用。
3. 不让 Gemini 返回 `char_start`、`char_end` 或页码。
4. 不用“全文第一个精确匹配”作为锚点回退。

## 11. `03_build_chunks.json` 去重合并方案

### 11.1 现状与冗余

当前 `03_build_chunks.json` 同时写入两个内容高度重叠的数组：

```json
{
  "chunks": [],
  "chunk_items": []
}
```

两个数组按 `chunk_seq` 一一对应，`chunk_id`、`chunk_seq`、`page_no`、`text`、`bbox`、`page_spans` 全部重复。当前 Gemini Files 阶段直接上传整个 `03_build_chunks.json`，等于把同一批 chunk 文本上传两次，是 TPM 浪费的主要来源。

两者的差异只有：

| 字段 | 当前 `chunks` | 当前 `chunk_items` | 说明 |
| --- | --- | --- | --- |
| `chunk_id` | 有 | 有 | 保留 |
| `chunk_seq` | 有 | 有 | 保留 |
| `page_no` | 有 | 有 | 保留 |
| `text` | 有 | 有 | 保留 |
| `bbox` | 有 | 有 | 保留 |
| `page_spans` | 有 | 有 | 保留 |
| `document_id` | 有 | 有或缺失 | 统一保留 |
| `block_ids` | 有 | 无 | 重建 `Chunk` 需要，保留 |
| `section` | 有 | 无 | 保留 |
| `block_type` | 无 | 有 | scope 和 evidence 需要，保留 |

因此可以合并成一个包含双方必要字段的 canonical chunk item。

### 11.2 全项目依赖审计

#### 生产侧

| 位置 | 当前行为 |
| --- | --- |
| `packages/document/src/powerpaleontology_document/chunking.py` | `build_chunks()` 同时返回 typed `chunks: list[Chunk]` 和 `chunk_items: list[dict]`；`serialize_chunks()` 只输出 `chunk_items` 子集字段 |
| `packages/document/src/powerpaleontology_document/provenance.py` | `chunk_payload()` 输出 `chunks` 数组使用的字段 |
| `packages/pipeline/src/powerpaleontology_pipeline/channels/gemini_recognition.py` | 把 `chunk_payload()` 结果写入 `chunks`，把 `serialize_chunks()` 结果写入 `chunk_items`，再把整个文件上传 Gemini |

#### 消费侧

| 消费者 | 对 `chunks` 的依赖 | 对 `chunk_items` 的依赖 |
| --- | --- | --- |
| `MentionLocation` / `locate_mentions()` | 需要 `chunk_id`、`chunk_seq`、`text`、页面 span 等重建后的 `Chunk` | 不直接依赖 |
| `parse_taxon_recognition()` | 不直接依赖 | 需要 `chunk_id`、`chunk_seq`、`text` |
| `build_taxon_scopes()` | 通过 `location.chunks` 使用 chunk 顺序 | 需要 `chunk_id`、`chunk_seq`、`block_type` |
| `build_evidence_pack()` | 通过 `location.chunks` 使用 chunk 顺序和文本 | 需要 `chunk_id`、`block_type` |
| GeoGPT rerank prompt | 需要重建后的 `Chunk`，尤其是 `chunk_id` 和 `text` | 传给 scope 和 evidence 构建 |
| `_load_chunks_json()` | 从 `chunks` 重建 `Chunk` | 如果存在 `chunk_items`，用它覆盖初始 `chunk_items` |
| Gemini 上传 | 无代码读取依赖，但整个文件都会被模型看到 | 同左 |

结论：磁盘上只需要一个 canonical 数组；内存中仍可以按需派生出 typed `Chunk` 和 mapping `chunk_items`，这样不改变现有函数签名和下游逻辑。

### 11.3 统一 schema

新的 `03_build_chunks.json` 顶层只保留一个数组：

```json
{
  "chunk_items": [
    {
      "chunk_id": "string",
      "document_id": "string",
      "chunk_seq": 0,
      "page_no": 1,
      "block_ids": ["string"],
      "block_type": "heading|paragraph|...",
      "section": "string or null",
      "text": "string",
      "bbox": {"x0": 0, "y0": 0, "x1": 0, "y1": 0},
      "page_spans": [
        {"page_no": 1, "bbox": {"x0": 0, "y0": 0, "x1": 0, "y1": 0}}
      ]
    }
  ]
}
```

选择 `chunk_items` 作为唯一键名，原因是识别、scope、evidence 的函数参数已经统一使用 `chunk_items`。

### 11.4 修改生产侧

1. 把 `serialize_chunks()` 升级为唯一 serializer，输出 11.3 的完整字段。
2. `build_chunks()` 继续返回 `chunks, chunk_items`：
   - `chunks` 是内存中的 typed 对象，供 `locate_mentions()`、rerank prompt 和 evidence 使用；
   - `chunk_items` 是磁盘 canonical payload，包含 `block_type`、`document_id`、`block_ids`、`section` 等完整字段。
3. `gemini_recognition.run_gemini_recognition()` 不再调用 `chunk_payload()` 生成第二个数组，改为：

```python
chunks_payload = {
    "chunk_items": chunk_items,
}
```

4. `chunk_payload()` 可以暂时保留，避免影响未知调用方；但 Gemini 主流程不再使用它。后续如果没有其他依赖，再删除。

### 11.5 修改消费侧

修改 `_load_chunks_json()`：

1. 优先读取 `payload["chunk_items"]`。
2. 为了兼容旧 debug 文件，如果 `chunk_items` 不存在，再读取旧的 `chunks`。
3. 对每个 item 校验必填字段：`chunk_id`、`document_id`、`chunk_seq`、`page_no`、`block_ids`、`block_type`、`text`。
4. 用同一个列表完成两件事：
   - 重建 `Chunk`；
   - 原样作为 `chunk_items` 返回。
5. 删除“先读 `chunks` 生成临时 `chunk_items`，再用 `chunk_items` 覆盖”的逻辑。

伪代码如下：

```python
raw_items = payload.get("chunk_items")
if raw_items is None:
    raw_items = payload.get("chunks")
if not isinstance(raw_items, list) or not raw_items:
    raise ValueError("chunks JSON has no chunk_items")

chunks = []
chunk_items = []
for item in raw_items:
    validate_chunk_item(item)
    chunks.append(chunk_item_to_chunk(item))
    chunk_items.append(item)

return chunks, chunk_items
```

### 11.6 兼容旧文件

由于 `data/output/debug/03_build_chunks.json` 已经存在旧格式，读取端必须支持两种形式：

| 输入格式 | 读取方式 |
| --- | --- |
| 新格式 `{"chunk_items": [...]}` | 直接读取 |
| 旧格式 `{"chunks": [...], "chunk_items": [...]}` | 优先读 `chunk_items`；如果旧 `chunk_items` 缺少 `document_id`、`block_ids` 或 `section`，从同序号的旧 `chunks` 中补齐 |
| 旧格式只有 `chunks` | 直接把 `chunks` 当作 raw items 读取，并要求能重建 `Chunk`；如果缺少 `block_type`，读取端应报错，不能猜测 |

这里不要求新代码继续写旧格式；只要求新代码能读取旧格式，方便已有 debug 目录继续运行。

### 11.7 Gemini 上传策略

合并后 `03_build_chunks.json` 不再重复上传整批文本，TPM 会明显下降。若仍接近 TPM 限制，再增加一个上传投影，而不是改变 canonical 文件：

```json
{
  "chunk_items": [
    {
      "chunk_id": "string",
      "chunk_seq": 0,
      "block_type": "heading|paragraph|...",
      "text": "string"
    }
  ]
}
```

该投影只用于 Gemini 输入，可以写入临时文件或内存文件；`03_build_chunks.json` 仍保留完整 canonical 字段，保证 channel 02 能重建 `Chunk` 和 `block_type`。

### 11.8 不变量与验收

合并后必须满足：

1. `build_chunks()` 返回的 `chunks` 数量、顺序、`chunk_id`、`chunk_seq`、`text` 与旧逻辑完全一致。
2. `locate_mentions()` 输入的 `Chunk` 与旧逻辑等价。
3. `parse_taxon_recognition()` 能继续使用 `chunk_id`、`chunk_seq`、`text`。
4. `build_taxon_scopes()` 能继续通过 `block_type` 判断 heading。
5. `build_evidence_pack()` 的 block_type 索引不变。
6. channel 02 能从新 `03_build_chunks.json` 同时重建 typed `chunks` 和 `chunk_items`。
7. 同一份文档重新生成的新文件中，同一段正文文本只出现一次，而不是在 `chunks` 和 `chunk_items` 中各出现一次。

建议新增或更新测试：

1. canonical serializer 输出包含全部统一字段；
2. 新格式文件可以重建 `Chunk`；
3. 旧双数组文件仍可被 `_load_chunks_json()` 读取；
4. 旧 `chunk_items` 缺失 `document_id`、`block_ids`、`section` 时能从旧 `chunks` 补齐；
5. Gemini mock 上传的文件只包含一个 chunk 数组；
6. channel 01 -> channel 02 的 debug 产物可以连续读取。

## 12. `select_body_region()` 区间优先级修改

### 12.1 现状

当前逻辑是：

1. 找到 `block_type == "heading"` 且归一化后等于 `introduction` 的 heading；
2. 取 Introduction 后面的第一个 heading 作为正文起点；
3. 找到 `references` 或 `reference` heading 作为终点；
4. 选择 `[start_index, reference_index)` 的 blocks。

该逻辑会在很多论文中把 Geological setting、Material、Methods 等前置章节也送入后续识别。下一步应优先截取正式分类学区间。

### 12.2 新的区间优先级

`select_body_region()` 改为两级策略：

1. **优先路径：Systematics 区间**
   - 找到一个 `block_type == "heading"` 且文本属于 Systematics / Taxonomy 模糊匹配的 block；
   - 起点是该 heading 的下一个 block，即 `systematic_index + 1`；
   - 终点是其后第一个 reference heading 的位置；
   - 选择 `[systematic_index + 1, reference_index)`，不包含 Systematics heading 本身，也不包含 References heading。

2. **回退路径：现有 Introduction 区间**
   - 只有在 heading 序列中找不到 Systematics / Taxonomy 匹配项时才使用；
   - 保持当前逻辑：从 Introduction 后第一个 heading 开始，到 References heading 前一个 block 结束；
   - 也就是保持 `[first_heading_after_introduction_index, reference_index)`。

两条路径都不修改、不重排、不删除 block，只改变传入 `build_chunks()` 的区间边界。

### 12.3 Systematics 模糊匹配规则

匹配只针对 `block_type == "heading"`，不扫描普通段落，避免正文句子里出现 “systematic” 时误判。

匹配前先做确定性归一化：

1. Unicode NFKC；
2. 转小写或 casefold；
3. 去掉 Markdown heading 符号、编号、前后空白；
4. 合并连续空白；
5. 不删除词语本体。

然后按下列目标词做模糊匹配：

| 类别 | 匹配目标 |
| --- | --- |
| 英式拼写 | `systematic palaeontology`, `palaeontology` |
| 美式拼写 | `systematic paleontology`, `paleontology` |
| 简写/同义标题 | `systematics`, `taxonomy`, `taxonomic` |
| 大小写变体 | `SYSTEMATIC PALAEONTOLOGY`, `SYSTEMATIC PALEONTOLOGY`, `SYSTEMATICS` 等 |

建议实现为白名单关键词加边界匹配，而不是任意子串匹配：

```text
systematic palaeontology
systematic paleontology
systematics
taxonomy
taxonomic
```

允许 heading 前后出现不影响语义的内容，例如：

```text
2. Systematic palaeontology
Systematic Palaeontology
SYSTEMATICS
Taxonomy
Taxonomic treatment
```

不建议只匹配裸词 `systematic`，因为 “systematic errors”、“systematic description of sediments” 一类标题容易误命中。

如果使用相似度阈值，建议保守设置：

1. 先做上述关键词精确匹配；
2. 再对没有命中的 heading 做 normalized edit distance 或 `difflib.SequenceMatcher.ratio()`；
3. 阈值不低于 `0.90`；
4. 必须命中上述核心词干，例如 `palaeont`、`paleont`、`systematic`、`systematics`、`taxonomy`、`taxonomic`。

这能兼容拼写、大小写和编号差异，同时避免把无关标题误判成 Systematics。

### 12.4 多个候选 heading 的选择

若出现多个 Systematics 类 heading，按以下顺序选择：

1. 如果存在 Introduction heading，优先选择 Introduction 之后、References 之前的第一个候选；
2. 如果没有 Introduction heading，选择文档中第一个候选；
3. 候选必须存在有效的后续 reference heading；
4. 如果候选后面没有 reference heading，不要悄悄回退，应抛出与现在一致的“缺少 References heading”错误。

这样可避免目录页、附录或其他次要标题干扰主区间选择。

### 12.5 Reference 边界

Reference 边界仍沿用现有规则：

```python
_REFERENCE_HEADINGS = {"references", "reference"}
```

选中 Systematics heading 后，向后搜索第一个 reference heading，并以其上边界结束。区间包括 reference 前最后一个 block，不包括 reference heading 本身。

### 12.6 失败语义

| 情况 | 行为 |
| --- | --- |
| 找到 Systematics heading 和后续 References heading | 使用 Systematics 区间 |
| 未找到 Systematics heading，但找到 Introduction 和后续 References heading | 回退到现有 Introduction 方案 |
| 未找到 Systematics heading，且未找到 Introduction heading | 保持现有错误：missing Introduction heading |
| 找到 Systematics heading，但无后续 References heading | 保持错误：missing References heading |
| 选出的区间没有任何 chunkable block | 保持现有错误：no chunkable blocks |

不新增隐藏回退。只要 Systematics heading 找到了，就不允许回退到 Introduction，避免静默扩大区间。

### 12.7 测试与验收

需要新增或更新以下测试：

1. `Systematic palaeontology` / `Systematic paleontology` 命中优先路径；
2. `SYSTEMATIC PALAEONTOLOGY` / `SYSTEMATICS` 命中优先路径；
3. `Taxonomy` / `Taxonomic treatment` 命中优先路径；
4. heading 前带编号或 Markdown 符号时仍能命中；
5. 普通段落中出现 “systematic” 不触发匹配；
6. 无 Systematics heading 时回退到现有 Introduction 方案；
7. Systematics 后没有 References 时抛错；
8. Systematics 区间不包含 Systematics heading 本身；
9. Systematics 区间在 References heading 前结束；
10. 用 `6.pdf` 验证 `02_select_body_region.json` 不再包含前言和 Methods，且从 Systematics heading 后第一个 block 开始。
