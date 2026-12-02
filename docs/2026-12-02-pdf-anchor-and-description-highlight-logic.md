# PDF 锚点红标与描述字段彩色高亮逻辑

## 1. 目标

本文档说明 `6.pdf.anchor_highlights.pdf` 中两类高亮的生成逻辑，便于后续把它整理进正式代码并自动运行。

共有两类标注：

1. **红色锚点高亮**：只标注流水线认定为目标类群正式处理起点的 `is_anchor=true` mention。
2. **描述字段彩色高亮**：标注每个目标类群提取到的描述字段证据 chunk；同一目标类群的所有描述字段使用同一颜色。

原有黄色高亮视为人工标注，不参与这两类自动清理。

## 2. 依赖输入

### 2.1 chunk 结构

来源示例：

```text
data/output/debug/03_build_chunks.json
```

其中的 `chunk_items` 是高亮定位的核心数据。每个 item 至少包含：

```json
{
  "chunk_id": "document-id-chunk-000123",
  "chunk_seq": 123,
  "page_no": 9,
  "block_type": "heading",
  "text": "Genus Solemya Lamarck, 1818",
  "bbox": {
    "x0": 56.7,
    "y0": 349.3,
    "x1": 206.7,
    "y1": 363.9
  },
  "page_spans": [
    {
      "page_no": 9,
      "bbox": {
        "x0": 56.7,
        "y0": 349.3,
        "x1": 206.7,
        "y1": 363.9
      }
    }
  ]
}
```

高亮时使用：

- `page_no`：定位 PDF 页码，PyMuPDF 页索引是 `page_no - 1`。
- `bbox`：限定文本搜索范围。
- `text`：用于本地文本匹配。

### 2.2 锚点 mention 结构

来源示例：

```text
data/output/debug/05_locate_mentions.json
```

每个 mention 包含：

```json
{
  "mention_id": "mention-...",
  "chunk_id": "document-id-chunk-000123",
  "chunk_seq": 123,
  "verbatim_name": "Solemya sp.",
  "scientific_name": "Solemya",
  "taxon_level": "open_nomenclature",
  "is_anchor": true,
  "char_start": 0,
  "char_end": 11,
  "sentence_text": "Solemya sp."
}
```

红色高亮只使用：

```text
is_anchor == true
```

### 2.3 提取结果结构

来源示例：

```text
data/output/6.pdf.full_extraction.json
```

顶层中的 `extractions` 是每个目标类群的提取结果：

```json
{
  "record": {
    "scientific_name": "Solemya",
    "taxon_level": "genus"
  },
  "evidence": {
    "record.scientific_name": [
      {
        "chunk_id": "document-id-chunk-000123",
        "unit_id": "unit-...",
        "quote": "Genus Solemya Lamarck, 1818"
      }
    ],
    "record.descriptions.type_species": [
      {
        "chunk_id": "document-id-chunk-000124",
        "unit_id": "unit-...",
        "quote": "Type species: ..."
      }
    ]
  }
}
```

彩色描述字段高亮只使用 key 以以下前缀开头的 evidence：

```text
record.descriptions.
```

也就是说，`record.scientific_name`、`record.taxon_level` 等证据不会参与描述字段彩色高亮。

## 3. 红色锚点高亮逻辑

### 3.1 目的

红色高亮表示“流水线当前认为这是该目标类群的正式锚点”。

旧的问题是把锚点名称在整页或整篇 PDF 中重新搜索，导致普通段落、引言、图注中的同名文本也被标红。因此，正确逻辑不能使用页面级全文搜索，而必须限制在锚点所在 chunk 的几何范围内。

### 3.2 流程

1. 读取 `05_locate_mentions.json`。
2. 筛选出所有：

   ```python
   mention["is_anchor"] is True
   ```

3. 对每个锚点，通过 `chunk_id` 或 `chunk_seq` 找到对应 chunk。
4. 取该 chunk 的：

   ```text
   page_no
   bbox
   ```

5. 将 `bbox` 转成 PyMuPDF 的 `Rect`：

   ```python
   clip = fitz.Rect(
       bbox["x0"],
       bbox["y0"],
       bbox["x1"],
       bbox["y1"],
   )
   ```

6. 只在这个 `clip` 内搜索锚点原文：

   ```python
   quads = page.search_for(
       mention["verbatim_name"],
       clip=clip,
       quads=True,
   )
   ```

7. 对命中的 quads 添加红色 Highlight annotation。

   PyMuPDF 红色使用 RGB：

   ```python
   (1.0, 0.0, 0.0)
   ```

8. 保存 PDF。

### 3.3 清理旧红标

自动生成前应先删除旧红色高亮，避免重复叠加。

判断条件：

```python
annot.type[1] == "Highlight"
and (annot.colors or {}).get("stroke") == [1.0, 0.0, 0.0]
```

只删除满足该条件的 annotation。

黄色人工高亮的颜色是：

```python
[1.0, 1.0, 0.0]
```

不应删除。

### 3.4 关键原则

红色高亮必须满足：

```text
is_anchor=true 的 mention
→ 找到该 mention 所在 chunk
→ 在该 chunk bbox 内精确匹配 verbatim_name
→ 只高亮匹配到的 quads
```

不允许：

```text
is_anchor=true 的名称
→ 在整页或全文搜索
```

后者会把同名普通提及也标红。

## 4. 描述字段彩色高亮逻辑

### 4.1 目的

为每个目标类群提取到的描述字段添加颜色标注：

- 同一个目标类群的不同描述字段使用同一种颜色。
- 不同目标类群使用不同颜色。
- 如果某个目标类群的所有描述字段都是 `null`，跳过。

### 4.2 描述字段范围

只读取 evidence 中形如：

```text
record.descriptions.<field_name>
```

的字段。

例如：

```text
record.descriptions.type_species
record.descriptions.type_material
record.descriptions.type_locality
record.descriptions.type_horizon
record.descriptions.etymology
record.descriptions.material
record.descriptions.diagnosis
record.descriptions.comparisons
record.descriptions.description
record.descriptions.remarks
record.descriptions.dimensions
record.descriptions.occurrence
record.descriptions.internal_morphology
record.descriptions.shell_microstructure
record.descriptions.stratigraphic_and_geographic_range
```

### 4.3 颜色分配

本次实现使用 42 个颜色槽位，每个目标类群按 extraction 顺序分配一个颜色。

示例逻辑：

```python
import colorsys

def make_palette(count: int) -> list[tuple[float, float, float]]:
    return [
        colorsys.hls_to_rgb(index / count, 0.75, 0.62)
        for index in range(count)
    ]
```

然后：

```python
color = palette[index]
```

PyMuPDF 的颜色值范围是 `0.0` 到 `1.0`。

如果目标类群数量不是 42，应按实际数量生成 palette。由于有 3 个目标类群描述字段全空，当前实际使用的颜色数是 39。

### 4.4 evidence 到 chunk 的映射

对每个目标类群：

1. 找出所有 `record.descriptions.*` evidence。
2. 收集其中出现的 `chunk_id`。
3. 按 `chunk_id` 去重。
4. 对每个 chunk：
   - 取 `page_no`；
   - 取 `bbox`；
   - 在该矩形上添加同色 Highlight annotation。

示意：

```text
taxon
→ record.descriptions.* evidence
→ 多个 chunk_id
→ 去重
→ 每个 chunk bbox
→ 同一 taxon 的 bbox 全部使用同一颜色
```

### 4.5 annotation 附注

每个彩色高亮应写入 annotation info：

- `title`：目标类群学名和分类阶元；
- `content`：说明这是哪个目标类群的哪些描述字段。

示例：

```python
annot.set_info(
    title=f"{taxon} ({taxon_level})",
    content=(
        f"Target taxon: {taxon} ({taxon_level})\n"
        f"Description fields: {', '.join(field_names)}"
    ),
)
```

这样在 PDF 阅读器中打开注释面板时，可以看到该高亮属于哪个目标类群以及覆盖了哪些描述字段。

### 4.6 跳过规则

如果满足以下任一条件，则跳过该目标类群的描述字段彩色高亮：

```python
not field_names
```

或：

```python
not chunk_ids
```

本次运行跳过的是：

```text
Neilonella (genus)
Pleuromya (genus)
Xylophagella (genus)
```

## 5. 保存策略

推荐流程：

1. 修改前创建备份，例如：

   ```text
   6.pdf.anchor_highlights.before_xxx.pdf
   ```

2. 先写入临时文件：

   ```text
   6.pdf.anchor_highlights.tmp.pdf
   ```

3. 保存成功后再替换原文件。

PyMuPDF 保存示例：

```python
document.save(temp_path, garbage=4, deflate=True)
```

不要在阅读器打开原 PDF 时直接替换。Windows 下原文件可能被锁定，导致保存或替换失败。

## 6. 后续代码化建议

建议将这两类高亮拆成独立函数：

```text
highlight_anchor_mentions()
highlight_description_fields()
```

推荐输入输出：

```text
highlight_anchor_mentions(
    pdf_path,
    mentions_path,
    chunks_path,
) -> HighlightReport

highlight_description_fields(
    pdf_path,
    extraction_path,
    chunks_path,
) -> HighlightReport
```

`HighlightReport` 可以记录：

```json
{
  "removed_annotations": 42,
  "added_annotations": 42,
  "highlighted_taxa": 39,
  "skipped_taxa": 3,
  "failed_taxa": [],
  "output_path": "data/output/6.pdf.anchor_highlights.pdf"
}
```

为了让函数可重复运行，建议给自动生成的彩色高亮加稳定标识，例如：

```text
title = "PowerPaleontology | <scientific_name> | <taxon_level>"
```

或者使用 annotation 的自定义 metadata/subject。重复运行前先删除带该标识的旧彩色 annotation，再重新添加。

## 7. 常见坑

1. **不要按名称全文搜索**
   同一类群名称可能出现在引言、地层描述、材料列表、比较讨论或图注中。

2. **不要假设一个锚点等于一个 PDF 矩形**
   一个逻辑 mention 在 PDF 上可能跨行，搜索结果会返回多个 quads。

3. **不要删除黄色标注**
   黄色高亮是人工标注。

4. **不要用页面索引时忘记减一**
   项目中的 `page_no` 通常从 1 开始，PyMuPDF 页索引从 0 开始。

5. **注意文件锁**
   如果 PDF 已在阅读器中打开，Windows 可能禁止替换原文件。

6. **颜色数量应随目标类群数量变化**
   固定 42 个颜色只适合当前文档；通用实现应按 `len(extractions)` 或去重后的目标类群数生成。
