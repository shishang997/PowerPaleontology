# Gemini 识别 + GeoGPT 重排与字段填充重构方案

日期：2026-12-01

## 1. 需求摘要

本方案按以下四点重构 PDF 抽取流程：

1. `scripts/` 不再只依赖 `main.py` 作为唯一入口，而是拆成两个可独立运行的通道：
   - **Channel 1：Gemini 实体识别**
   - **Channel 2：GeoGPT 证据重排 + 按字段填充**
2. 实体识别只保留 Gemini。GeoGPT 不再做目标实体识别。
3. GeoGPT 不再做一次性的大 JSON 总结输出。它只在证据检索之后做重排，挑选最相关且具有上下文关系的文本，并按预先确定的字段结构逐个填充摘要和置信度。
4. 正文区间选择改为：从 `Introduction` 标题之后的下一个 heading 所在 block 开始，而不是从 `Introduction` 后的下一个普通 block 开始。

## 2. 现状问题

当前存在三条混在一起的路径：

- `scripts/main.py` 使用 GeoGPT 做实体识别，Gemini 做最终抽取；
- `scripts/llm_swap_pipeline.py` 使用 Gemini Files 做实体识别，GeoGPT 做最终一次性 JSON 抽取；
- `scripts/01_llm_swap_pipeline.py` 与 `scripts/02_llm_swap_pipeline.py` 是临时拆分出的断点运行版本。

这带来三个问题：

1. 实体识别路径不统一，GeoGPT 识别逻辑仍然留在 `main.py` 和 `recognize_taxa.py` 中。
2. GeoGPT 最终抽取要求一次输出完整、深层嵌套的 JSON，实际运行中已经出现 `JSONDecodeError`、schema 校验失败和请求超时。
3. `packages/extraction/src/powerpaleontology_extraction/body_region.py` 的文档注释描述为“Introduction 后的下一个 heading”，但代码实际使用：

   ```python
   document.blocks[introduction_index + 1 : reference_index]
   ```

   也就是 `Introduction` 后的下一个 block，行为与注释和目标规则不一致。

## 3. 目标架构

重构后的主流程如下：

```mermaid
flowchart LR
    A[PDF] --> B[parse_document]
    B --> C[select_body_region]
    C --> D[build_chunks]
    D --> E[Gemini Files 实体识别]
    E --> F[locate_mentions]
    F --> G[build_scopes]
    G --> H[retrieve_evidence]
    H --> I[GeoGPT chunk 重排]
    I --> J[GeoGPT 按字段填充]
    J --> K[最终报告]
```

两条通道的边界是 `04_recognize_taxa.json`：

```text
Channel 1:
01_parse_document.json
02_select_body_region.json
03_build_chunks.json
04_recognize_taxa.json

Channel 2:
05_locate_mentions.json
06_build_scopes.json
07_retrieve_evidence.json
08_geogpt_rerank.json
09_field_fills.json
最终 full_extraction.json
```

这样可以在 Gemini 可用网络下运行 Channel 1，在 GeoGPT 可用网络下运行 Channel 2。

## 4. `scripts/` 目录调整

### 4.1 删除或废弃

新通道稳定后删除以下入口和旧逻辑：

```text
scripts/main.py
scripts/llm_swap_pipeline.py
scripts/01_llm_swap_pipeline.py
scripts/02_llm_swap_pipeline.py
scripts/recognize_taxa.py
scripts/extract_taxa.py
```

其中：

- `recognize_taxa.py` 属于 GeoGPT 实体识别，应整体删除；
- `extract_taxa.py` 是 Gemini/GeoGPT 一次性完整 JSON 抽取，应被新的按字段填充流程替换；
- `main.py` 不再作为唯一总入口。

### 4.2 新入口

建议使用可被 Python 正常导入的文件名：

```text
scripts/channel_01_gemini_recognition.py
scripts/channel_02_geogpt_rerank_fill.py
```

运行方式：

```powershell
python -m scripts.channel_01_gemini_recognition --pdf data/6.pdf --debug
python -m scripts.channel_02_geogpt_rerank_fill --debug
```

如果必须保留 `01_xxx.py`、`02_xxx.py` 这种数字开头文件名，也可以用脚本路径直接运行；但它们不适合作为普通 Python 模块导入。

### 4.3 保留的公共模块

以下模块继续保留：

```text
scripts/common.py
scripts/parse_document.py
scripts/select_body_region.py
scripts/build_chunks.py
scripts/locate_mentions.py
scripts/build_scopes.py
scripts/retrieve_evidence.py
scripts/write_report.py
```

`packages/geogpt_adapter` 继续保留，但只服务 Channel 2 的重排和字段填充。

## 5. Channel 1：Gemini 实体识别

Channel 1 的职责只有实体识别，不做证据总结，不做最终字段抽取。

### 5.1 步骤

1. 解析 PDF，输出 `01_parse_document.json`。
2. 选择正文区间，输出 `02_select_body_region.json`。
3. 构建 chunks，输出 `03_build_chunks.json`。
4. 将 `03_build_chunks.json` 上传到 Gemini Files。
5. 调用 Gemini 识别目标实体。
6. 解析并校验识别结果，输出 `04_recognize_taxa.json`。

### 5.2 网络边界

Channel 1 只访问 Gemini。

不应该在这个阶段导入或调用：

- `GeoGPTHTTPAdapter`
- `GeoGPTConfig`
- 任何 GeoGPT 目标识别 prompt

### 5.3 失败策略

Gemini 实体识别失败时，Channel 1 直接失败并写出可诊断的错误。

不建议在实体识别阶段回退到 GeoGPT，因为本方案明确要求 Gemini 是唯一实体识别通道。

## 6. Channel 2：GeoGPT 重排与字段填充

Channel 2 消费 Channel 1 的 JSON 产物，不再访问 Gemini。

### 6.1 前置阶段

1. 读取 `01_parse_document.json`。
2. 读取 `03_build_chunks.json`。
3. 读取 `04_recognize_taxa.json`。
4. 执行 `locate_mentions`，输出 `05_locate_mentions.json`。
5. 执行 `build_scopes`，输出 `06_build_scopes.json`。
6. 执行 `retrieve_evidence`，输出 `07_retrieve_evidence.json`。

这些阶段维持现有逻辑：

- 检索不跨 scope；
- 每个 `scientific_name` 只有一个 scope；
- 保留 `direct`、`scope_context`、`comparison` 分区；
- 保留 `retrieval_score`、`chunk_id`、`unit_id`、页码和坐标。

### 6.2 GeoGPT 重排阶段

在 `retrieve_evidence` 之后新增一个重排阶段，输出：

```text
08_geogpt_rerank.json
```

输入是每个 scope 的 `EvidencePack`，包含：

- 已按阅读顺序排列的 scope chunks；
- BM25 / 向量混合检索得到的候选 chunks；
- `direct_evidence`；
- `scope_context`；
- `comparison_evidence`；
- `retrieval_score`。

GeoGPT 的重排输出只要求返回少量 ID 和置信度，不要求返回大段原文：

```json
{
  "scope_id": "scope-xxxx",
  "ordered_chunk_ids": [
    "document-chunk-0010",
    "document-chunk-0011"
  ],
  "overall_confidence": "high | medium | low",
  "confidence_reason": "selected chunks form a contiguous material and description context"
}
```

程序端必须做以下校验：

1. `chunk_id` 必须属于当前 scope，不允许跨 scope 引用；
2. 重复 `chunk_id` 去重；
3. 未知 `chunk_id` 丢弃并写 warning；
4. 缺失或非法输出时回退到检索阶段已有排序；
5. 回退时标记 `rerank_fallback = true`，并降低置信度；
6. 相邻 `chunk_seq` 的 chunks 合并为上下文组。

重排结果不应让 GeoGPT 重新生成原文。最终用于字段填充的文本仍必须从 `03_build_chunks.json` 中按 `chunk_id` 反查，保证溯源。

### 6.3 上下文组

GeoGPT 给出排序后，程序端根据 `chunk_seq` 构建上下文组：

```text
group-1: chunk-0010, chunk-0011, chunk-0012
group-2: chunk-0020
group-3: chunk-0030, chunk-0031
```

一个上下文组应尽量满足：

1. `chunk_seq` 连续；
2. 属于同一个 scope；
3. 包含 direct evidence 或高相关 scope context；
4. 不为了凑长度而跨入下一个目标 scope。

`direct_evidence` 不应因为重排而丢失。重排阶段可以调整顺序和补充上下文，但不能把原本字段标签命中的证据排除出候选集。

## 7. 按字段填充，而不是一次性输出 JSON

当前失败的核心原因是要求 GeoGPT一次性输出完整 `TaxonExtraction` JSON。

重构后，GeoGPT 不再输出整棵 JSON 树。程序先创建确定结构的空模板，然后按字段关键词逐个填充。

### 7.1 字段清单

字段来自现有 schema：

- `record.scientific_name`
- `record.taxon_level`
- `record.taxonomic_classification.*`
- `record.descriptions.*`

其中：

1. `scientific_name` 与 `taxon_level` 可从 Gemini 识别结果和 scope 直接复制，不由 GeoGPT 生成；
2. `synonymy` 继续从识别阶段已保存的 synonymy/history 注入；
3. `taxonomic_classification.*` 与 `descriptions.*` 由 GeoGPT 按字段填充。

### 7.2 单字段请求

每个字段一次 GeoGPT 调用。prompt 只包含：

1. 当前目标名称；
2. 当前字段名，例如 `material`、`diagnosis`、`occurrence`；
3. 当前字段允许的标签别名；
4. 与该字段相关的重排上下文组；
5. 空值规则和证据规则。

GeoGPT 的输出模板应尽量小：

```json
{
  "field_path": "record.descriptions.material",
  "status": "filled | empty",
  "value": [
    "One specimen (ZPAL V.48/10), poorly preserved internal mold ..."
  ],
  "evidence": [
    {
      "chunk_id": "document-chunk-0010",
      "unit_id": "unit-xxxx",
      "quote": "One specimen (ZPAL V.48/10) ..."
    }
  ],
  "confidence": "high | medium | low",
  "confidence_reason": "direct material evidence is present and quote matches exactly"
}
```

程序端必须校验：

1. `field_path` 必须等于本次请求的字段；
2. 不允许模型返回其他字段；
3. `chunk_id` 和 `unit_id` 必须来自当前 evidence pack；
4. `quote` 必须能在对应 chunk 文本中找到；
5. JSON 解析失败时，该字段置空并写 warning；
6. 不允许一个字段失败导致整个目标失败。

### 7.3 减少无效调用

不必对每个目标的所有字段都调用 GeoGPT。

只有满足以下条件之一才发起字段填充：

1. `direct_evidence` 中已有该字段命中；
2. 混合检索返回了与该字段关键词相关的候选；
3. 重排后的上下文组包含该字段相关文本。

没有候选证据的字段直接置为 `null`，并记录：

```json
{
  "field_path": "record.descriptions.etymology",
  "status": "empty",
  "reason": "no candidate evidence"
}
```

这样可以显著降低调用次数和 GeoGPT 不稳定输出造成的影响。

### 7.4 合并结果

所有字段结果合并进预先创建的模板：

```json
{
  "record": {
    "scientific_name": "...",
    "taxon_level": "...",
    "taxonomic_classification": {
      "family": "...",
      "genus": "...",
      "species": "..."
    },
    "synonymy": null,
    "descriptions": {
      "material": ["..."],
      "diagnosis": ["..."],
      "description": ["..."]
    }
  },
  "evidence": {
    "record.descriptions.material": [
      {
        "chunk_id": "...",
        "unit_id": "...",
        "quote": "..."
      }
    ]
  }
}
```

合并后再运行现有 `TaxonExtraction` 校验：

- 禁止未知字段；
- 每个非空字段必须有 evidence；
- evidence 引用的 `chunk_id` 必须真实存在；
- 不允许跨 scope 伪造证据。

字段填充结果写入：

```text
09_field_fills.json
```

## 8. 置信度评价

置信度分为两层：

### 8.1 字段级置信度

每个 `FieldFillResult` 都包含：

```json
{
  "confidence": "high | medium | low",
  "confidence_reason": "..."
}
```

建议初始判定规则：

| 置信度 | 条件 |
|---|---|
| high | direct evidence 命中，quote 完整且能精确定位 |
| medium | scope context 命中，但缺少 direct evidence 或上下文组不完整 |
| low | 只有 comparison evidence、重排回退、quote 模糊或模型输出被拒绝 |

### 8.2 目标级置信度

目标级置信度由字段级置信度聚合：

```json
{
  "overall_confidence": "high | medium | low",
  "needs_review": true,
  "review_reasons": [
    "record.descriptions.occurrence has low confidence",
    "GeoGPT rerank fell back to retrieval order"
  ]
}
```

以下情况应标记 `needs_review = true`：

1. 出现 `empty_scope` warning；
2. GeoGPT 重排失败并回退；
3. 任一核心描述字段为 low confidence；
4. 单字段 JSON 解析失败；
5. quote 无法在原文中定位。

置信度结果不应覆盖抽取值，只作为审查信号写入报告。

## 9. 正文区间规则修改

当前 `select_body_region()` 的行为是：

```python
region_blocks = document.blocks[introduction_index + 1 : reference_index]
```

即从 `Introduction` 后的下一个 block 开始。

目标行为是：

1. 找到 `Introduction` heading；
2. 找到它之后的下一个 heading；
3. 从该 heading 所在 block 开始切分；
4. 一直保留到 `References` heading 之前。

目标伪代码：

```python
start_index = next(
    (
        index
        for index, heading_text in heading_positions
        if index > introduction_index
    ),
    None,
)

if start_index is None or start_index >= reference_index:
    raise ValueError(
        "Markdown body region is invalid: "
        "no heading after Introduction before References"
    )

region_blocks = document.blocks[start_index:reference_index]
prefix_text = "\n\n".join(
    block.text for block in document.blocks[:start_index]
)
start_char = len(prefix_text) + len("\n\n")
```

同时：

1. `prefix_text` 必须同步改为 `document.blocks[:start_index]`；
2. `start_char` 必须指向新的第一个正文 heading；
3. 如果 `Introduction` 后没有 heading，应抛出明确错误；
4. 如果下一个 heading 就是 `References`，说明没有正文内容，也应抛出明确错误；
5. `body_region.py` 的文档注释必须与实现保持一致。

修改后，`03_build_chunks.json` 的内容会变化，因此旧的 `04` 以后所有 debug 产物都需要重新生成。

## 10. 实施顺序

建议按以下顺序实施，避免一次性改动过大：

### Phase 1：修正正文区间

修改：

```text
packages/extraction/src/powerpaleontology_extraction/body_region.py
```

验收：

1. `Introduction` 后的第一个普通 block 不再进入 chunks；
2. `Introduction` 后的第一个 heading block 成为 chunks 起点；
3. 旧 debug 输出被重新生成；
4. 增加单元测试覆盖普通文本块夹在两个 heading 之间的情况。

### Phase 2：拆分两条通道

新增：

```text
scripts/channel_01_gemini_recognition.py
scripts/channel_02_geogpt_rerank_fill.py
```

先让 Channel 2 临时复用旧的最终抽取逻辑，保证输入输出文件打通。

验收：

1. Channel 1 不调用 GeoGPT；
2. Channel 2 不调用 Gemini；
3. 两条通道可以通过 JSON 文件衔接；
4. 旧 `main.py` 和旧 llm_swap 入口进入待删除状态。

### Phase 3：新增 GeoGPT 重排

新增：

```text
packages/extraction/src/powerpaleontology_extraction/rerank.py
scripts/rerank_context.py
```

或先放在 scripts 层，验证稳定后再下沉到 extraction 包。

验收：

1. GeoGPT 只返回 chunk ID 排序和置信度；
2. 不返回大段原文；
3. 程序端校验 scope、chunk ID 和上下文连续性；
4. 输出 `08_geogpt_rerank.json`。

### Phase 4：替换一次性 JSON 抽取

新增：

```text
packages/extraction/src/powerpaleontology_extraction/field_fill.py
scripts/fill_fields.py
```

验收：

1. 删除“GeoGPT 一次输出完整 `TaxonExtraction`”的调用；
2. 每个字段单独请求；
3. 单字段失败不影响其他字段；
4. 字段结果合并后仍通过现有 schema 校验；
5. 输出 `09_field_fills.json`。

### Phase 5：清理旧路径

删除：

```text
scripts/main.py
scripts/llm_swap_pipeline.py
scripts/01_llm_swap_pipeline.py
scripts/02_llm_swap_pipeline.py
scripts/recognize_taxa.py
scripts/extract_taxa.py
```

同时更新 README、docs 和测试中的入口说明。

## 11. 测试计划

### 11.1 正文区间测试

构造 block 序列：

```text
Title
Introduction
Intro paragraph
Material and methods
Study area
References
```

断言：

1. `Intro paragraph` 不进入 region；
2. `Material and methods` heading 是 region 第一个 block；
3. `References` 不进入 region；
4. `start_char` 指向 `Material and methods`。

### 11.2 Gemini 识别测试

使用 fake Gemini Files adapter 验证：

1. 上传的是 `03_build_chunks.json`；
2. 返回目标能解析为 `TaxonRecognition`；
3. 不调用 GeoGPT。

### 11.3 GeoGPT 重排测试

使用 fake GeoGPT adapter 验证：

1. 正常排序时按 GeoGPT 顺序输出；
2. 未知 chunk ID 被丢弃；
3. 非法输出回退到检索排序；
4. 回退时置信度降低；
5. 相邻 chunk 被合并为上下文组。

### 11.4 字段填充测试

使用 fake GeoGPT adapter 验证：

1. 一次只请求一个字段；
2. `field_path` 不匹配时拒绝；
3. quote 不在原文时拒绝；
4. 单字段 JSON 失败不影响其他字段；
5. 合并后的结果能通过 `TaxonExtraction` 校验。

## 12. 验收标准

重构完成后，项目应满足：

1. 实体识别只有 Gemini 一个入口；
2. GeoGPT 不再参与实体识别；
3. GeoGPT 不再一次性输出完整总结 JSON；
4. GeoGPT 的职责限定为重排 chunks、选择上下文组、按字段填充摘要和置信度；
5. 每个字段都有独立失败状态，不会因单字段失败导致整篇文档失败；
6. 每个非空字段都有可溯源 evidence；
7. Channel 1 与 Channel 2 可以在不同网络环境中分别运行；
8. 正文区间从 `Introduction` 后的第一个 heading block 开始。

## 13. 风险与控制

| 风险 | 控制方式 |
|---|---|
| 字段逐个调用会增加请求数 | 只对有候选证据的字段调用；可按 `scope_id + field_path + evidence_hash` 缓存 |
| GeoGPT 重排仍可能输出非法 JSON | 只要求返回 ID 列表；失败时回退检索顺序并降低置信度 |
| 上下文组可能跨目标 | 程序端禁止跨 scope；相邻性只能在当前 scope 内判断 |
| Gemini 识别结果变化会影响后续阶段 | 修改正文区间后必须重新运行 Channel 1 和 Channel 2 |
| 置信度评价本身不稳定 | GeoGPT 只给评价，程序端仍使用 evidence 命中情况做硬校验 |

## 14. 推荐默认策略

第一阶段落地时建议采用保守配置：

1. Gemini 只识别实体；
2. GeoGPT 重排失败时回退检索顺序，不中断流程；
3. 字段填充失败时字段置空，不中断目标；
4. `low confidence` 只标记 `needs_review`，不自动删除结果；
5. 先对 `DESCRIPTION_FIELDS` 逐字段调用，验证稳定后再扩展到全部阶元字段。

这样可以优先解决当前最大的问题：GeoGPT 一次性大 JSON 输出不稳定。
