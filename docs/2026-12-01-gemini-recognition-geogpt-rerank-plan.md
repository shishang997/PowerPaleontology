# Gemini 识别 + GeoGPT 重排与字段填充重构方案

日期：2026-12-01

## 1. 需求摘要

本方案按以下四点重构 PDF 抽取流程：

1. `scripts/` 不再只依赖 `main.py` 作为唯一入口，而是拆成两个可独立运行的通道：
   - **Channel 1：Gemini 实体识别**
   - **Channel 2：GeoGPT 证据重排 + 按字段填充**
2. 实体识别只保留 Gemini。GeoGPT 不再做目标实体识别。
3. GeoGPT 不再做一次性的大 JSON 总结输出。它只在证据检索之后对 chunks 做 top-k 重排，并按预先确定的字段结构逐个选择相关 chunk / unit ID；程序端再根据 ID 回查原文并填入最终模板。
4. 正文区间选择改为：从 `Introduction` 标题之后的下一个 heading 所在 block 开始，而不是从 `Introduction` 后的下一个普通 block 开始。
5. is_anchor不以第一顺位确定，由Gemini提供线索。
6. 结构调整，避免逻辑重合和冲突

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
    E --> F[locate_mentions<br/>用 anchor 上下文选位置]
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

## 4. `scripts/` 与 `packages/extraction/` 结构调整

### 4.1 当前边界问题

当前 `scripts/` 与 `packages/extraction/` 的职责互相渗透：

1. `scripts/main.py` 承担了完整业务编排、模型适配器生命周期、debug 文件路径和最终报告输出。
2. `scripts/common.py` 同时承担环境加载、本地 package import、JSON 写盘、文档/chunk 序列化。它不是纯粹的公共工具层。
3. `scripts/parse_document.py`、`scripts/build_chunks.py`、`scripts/write_report.py` 实际是生产阶段逻辑，而不是临时维护脚本。
4. `scripts/select_body_region.py`、`scripts/locate_mentions.py`、`scripts/build_scopes.py`、`scripts/retrieve_evidence.py` 大多只是包函数的薄包装，造成了两个入口名字重复。
5. `scripts/recognize_taxa.py` 与 `packages/extraction/taxon_recognition.py` 都包含 GeoGPT 实体识别相关流程和 prompt 逻辑。
6. `scripts/build_chunks.py` 通过 `extraction.serialize_taxon_recognition_chunks` 依赖语义抽取包，导致文档分块被识别阶段需求耦合。
7. `packages/extraction/body_region.py` 是文档切分逻辑，不是语义抽取契约，放在 extraction 包里边界不清。
8. `packages/extraction/evidence_retrieval.py` 混合了三类内容：通用检索融合、领域证据模型、字段标签词典。
9. `scripts/llm_swap_pipeline.py` 与 `scripts/01_llm_swap_pipeline.py`、`scripts/02_llm_swap_pipeline.py` 重复编排同一条路径。

### 4.2 目标分层

重构后采用以下依赖方向：

```text
scripts  ->  pipeline  ->  document + extraction + adapters
apps/worker -> pipeline
extraction -> core + retrieval
document -> core + mineru_adapter + chunking
adapters -> core
```

各层职责如下：

| 层 | 职责 | 禁止事项 |
|---|---|---|
| `packages/core` | 纯领域模型：`ParsedDocument`、`Block`、`Chunk`、坐标和页面 span | 不导入 LLM、CLI、文件 IO、数据库适配器 |
| `packages/document` | PDF 解析、正文区间选择、chunk 构建、文档/chunk 溯源序列化 | 不导入 Gemini/GeoGPT 适配器，不做字段抽取 |
| `packages/retrieval` | BM25、向量相似度、RRF 等通用检索原语 | 不理解属种、字段路径或 debug 文件 |
| `packages/extraction` | 语义抽取契约：实体识别 schema、mention 定位、taxon scope、evidence pack、重排 schema、字段填充 schema、证据校验 | 不写 argparse、不写 debug JSON、不直接创建 HTTP client |
| `packages/*_adapter` | 外部系统适配器：MinerU、Gemini、GeoGPT、embedding | 不做业务编排，不写报告 |
| `packages/pipeline` | 两条通道的编排、stage state、adapter 生命周期、环境加载、报告写盘 | 不把业务规则复制到 pipeline；只调用 document/extraction/adapters |
| `apps/worker` | 批量任务、队列、后台执行 | 不重复实现 stage 逻辑 |
| `scripts/` | 本地开发入口和薄 CLI wrapper | 不包含 schema、prompt、解析器、报告模型或业务编排 |

### 4.3 目标目录结构

```text
packages/
  core/
    src/powerpaleontology_core/
      models.py

  document/
    src/powerpaleontology_document/
      __init__.py
      models.py          # MarkdownRegion
      ingestion.py       # parse_document()
      region.py          # select_body_region()
      chunking.py        # build_chunks(), serialize_chunks()
      provenance.py      # bbox/page span/block/chunk/document payload

  retrieval/
    src/powerpaleontology_retrieval/
      lexical.py
      semantic.py        # 如后续抽离
      fusion.py          # RRF / hybrid ranking

  extraction/
    src/powerpaleontology_extraction/
      __init__.py
      recognition.py     # TaxonRecognition / target / warning / parser
      mention_location.py
      taxon_scope.py
      evidence.py        # ChunkEvidenceUnit / EvidencePack / ScopeEvidenceRetriever
      rerank.py          # GeoGPT 重排输入输出 schema 和 ID 校验
      field_fill.py      # 单字段填充输入输出 schema 和合并逻辑
      prompts.py         # 仍保留在 extraction 包中的 prompt builder
      extraction_parser.py
      validation.py

  pipeline/
    src/powerpaleontology_pipeline/
      __init__.py
      errors.py
      bootstrap.py       # load_env / local package path
      state.py           # stage path / atomic JSON state
      io.py              # input path resolution
      reporting.py
      channels/
        gemini_recognition.py
        geogpt_rerank_fill.py

  gemini_adapter/
  geogpt_adapter/
  embedding_adapter/
  mineru_adapter/
  chunking/
```

`packages/chunking` 仍保留为通用 chunker。`packages/document/chunking.py` 负责把它与正文区间、溯源序列化组合起来。

### 4.4 文件迁移与删除

| 当前文件 | 处理方式 |
|---|---|
| `scripts/common.py` | 拆分到 `pipeline/bootstrap.py`、`pipeline/state.py`、`pipeline/io.py`、`document/provenance.py` |
| `scripts/parse_document.py` | 迁移为 `packages/document/ingestion.py` |
| `scripts/select_body_region.py` | 删除；调用 `packages/document/region.py` |
| `packages/extraction/body_region.py` | 迁移为 `packages/document/region.py` |
| `scripts/build_chunks.py` | 迁移为 `packages/document/chunking.py` |
| `extraction.serialize_taxon_recognition_chunks` | 迁移为通用 `document.serialize_chunks()`，不再叫 recognition chunks |
| `scripts/locate_mentions.py` | 删除；pipeline 直接调用 `extraction.mention_location` |
| `scripts/build_scopes.py` | 删除；pipeline 直接调用 `extraction.taxon_scope` |
| `scripts/retrieve_evidence.py` | 删除；pipeline 直接调用 `extraction.evidence` |
| `scripts/write_report.py` | 迁移为 `packages/pipeline/reporting.py` |
| `scripts/main.py` | 删除；业务编排迁入 `packages/pipeline/channels/` |
| `scripts/llm_swap_pipeline.py` | 删除；拆入两个 channel |
| `scripts/01_llm_swap_pipeline.py` | 删除；被 Channel 1 替代 |
| `scripts/02_llm_swap_pipeline.py` | 删除；被 Channel 2 替代 |
| `scripts/recognize_taxa.py` | 删除；GeoGPT 实体识别不再保留 |
| `scripts/extract_taxa.py` | 删除；一次性完整 JSON 抽取被 field fill 替代 |
| `packages/extraction/evidence_retrieval.py` | 拆分：通用融合进 `retrieval`，领域 evidence 进 `extraction/evidence.py` |
| `packages/extraction/taxon_recognition.py` | 拆分：识别 schema/parser 留在 `extraction`，chunk 序列化迁到 `document`，GeoGPT 实体识别 prompt 删除 |
| `packages/extraction/parser.py` | 重命名为 `extraction_parser.py`，避免与 PDF parser 混淆 |

### 4.5 新入口

`scripts/` 只保留两个薄 CLI：

```text
scripts/channel_01_gemini_recognition.py
scripts/channel_02_geogpt_rerank_fill.py
```

示例：

```powershell
python -m scripts.channel_01_gemini_recognition --pdf data/6.pdf --debug
python -m scripts.channel_02_geogpt_rerank_fill --debug
```

这两个文件只做参数解析和调用：

```python
from powerpaleontology_pipeline.channels.gemini_recognition import run_channel
```

```python
from powerpaleontology_pipeline.channels.geogpt_rerank_fill import run_channel
```

不建议保留 `01_xxx.py`、`02_xxx.py` 作为正式模块名，因为数字开头文件不适合正常 Python import。

### 4.6 `packages/extraction/` 的具体约束

`packages/extraction/` 重构后只保留语义抽取契约和纯领域服务：

1. 可以定义 `TaxonRecognition`、`MentionLocation`、`TaxonScope`、`EvidencePack`、`GeoGPTRerankResult`、`FieldFillResult` 等 schema。
2. 可以实现 mention 定位、scope 构建、字段候选校验、ID 回查校验和证据归属校验。
3. 可以通过构造函数注入 `EmbeddingAdapter`、`GeminiCompleter`、`GeoGPTCompleter` 等协议。
4. 不得导入 `scripts.*`。
5. 不得使用 `data/output/debug` 这类固定路径。
6. 不得直接创建 `httpx.Client`。
7. 不得写最终报告。
8. 不得知道 Channel 1 / Channel 2 的 CLI 参数。

### 4.7 `packages/pipeline/` 的具体约束

`packages/pipeline/` 只负责跨阶段协调：

1. 创建和关闭 adapter；
2. 组装 channel；
3. 管理 stage 文件编号和路径；
4. 原子写出中间 JSON；
5. 调用 document / extraction 的领域服务；
6. 校验两个通道之间的 state 接口；
7. 生成最终报告。

它不得复制或重写 document/extraction 内部逻辑。

### 4.8 依赖与安装

新增 package 后应补充对应 `pyproject.toml`：

```text
packages/document/pyproject.toml
packages/pipeline/pyproject.toml
```

依赖关系：

```text
powerpaleontology-document:
  powerpaleontology-core
  powerpaleontology-mineru-adapter
  powerpaleontology-chunking

powerpaleontology-extraction:
  powerpaleontology-core
  powerpaleontology-retrieval

powerpaleontology-pipeline:
  powerpaleontology-document
  powerpaleontology-extraction
  powerpaleontology-gemini-adapter
  powerpaleontology-geogpt-adapter
  powerpaleontology-embedding-adapter
```

本地开发可以使用 editable install，或继续在根 `pyproject.toml` 的 `pythonpath` 中加入：

```text
packages/document/src
packages/pipeline/src
```

## 5. Channel 1：Gemini 实体识别

Channel 1 的职责只有实体识别，不做证据总结，不做最终字段抽取。

### 5.1 步骤

1. 解析 PDF，输出 `01_parse_document.json`。
2. 选择正文区间，输出 `02_select_body_region.json`。
3. 构建 chunks，输出 `03_build_chunks.json`。
4. 将 `03_build_chunks.json` 上传到 Gemini Files。
5. 调用 Gemini 识别目标实体，并要求每个 target 返回 anchor 上下文，即目标 `verbatim_name` 的前一句和后一句原文。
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

### 5.4 Gemini anchor 上下文

Gemini 不返回 `chunk_id`、`char_start` 或 `char_end`。它只在每个 target 中额外返回一个 `anchor_context`，用于帮助本地定位这个目标在全文中的正式出现位置：

```json
{
  "targets": [
    {
      "verbatim_name": "string",
      "scientific_name": "string",
      "taxon_level": "genus|subgenus|species|subspecies|variety|form|open_nomenclature",
      "anchor_context": {
        "preceding_sentence": "string",
        "following_sentence": "string"
      }
    }
  ]
}
```

`anchor_context` 的规则如下：

1. `preceding_sentence` 是目标 `verbatim_name` 所在句子之前的上一句原文。
2. `following_sentence` 是目标 `verbatim_name` 所在句子之后的下一句原文。
3. 两个字段都必须从 `03_build_chunks.json` 中逐字复制，不总结、不改写、不翻译、不规范化。
4. 上下文不能包含 `verbatim_name` 本身。
5. 如果目标位于文章开头或结尾，对应方向返回空字符串。
6. 如果同一科学名在文中多次出现，Gemini 应选择其判断为正式处理或 dedicated treatment 的那一次出现来生成上下文。
7. `anchor_context` 是可选字段。旧产物或模型未返回该字段时，保留当前“第一个精确匹配作为 anchor”的行为。

`TaxonRecognitionTarget` 需要能保留 `anchor_context`，`TaxonMention` 不需要新增字段。上下文只用于本地 anchor 选择，不用于生成或替换原文。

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

`locate_mentions` 仍然使用 `verbatim_name` 做本地精确匹配。Gemini 返回的 `anchor_context` 只用于在多个候选出现位置中选择 `is_anchor = true` 的那一处。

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

GeoGPT 的重排输出只要求返回少量 ID 和置信度，不要求返回大段原文。

`top_k` 由配置控制。GeoGPT 可以只返回一个 chunk，也可以返回多个 chunks。如果返回多个 chunks，每个 returned chunk 都必须带有自己的置信度：

```json
{
  "scope_id": "scope-xxxx",
  "reranked_chunks": [
    {
      "rank": 1,
      "chunk_id": "document-chunk-0010",
      "confidence": "high | medium | low"
    },
    {
      "rank": 2,
      "chunk_id": "document-chunk-0011",
      "confidence": "high | medium | low"
    }
  ]
}
```

程序端必须做以下校验：

1. `chunk_id` 必须属于当前 scope，不允许跨 scope 引用；
2. 重复 `chunk_id` 去重；
3. 未知 `chunk_id` 丢弃并写 warning；
4. 缺失或非法输出时回退到检索阶段已有排序；
5. 输出数量超过 `top_k` 时只保留前 `top_k` 个；
6. 回退时标记 `rerank_fallback = true`，该次重排置信度置为 `low`。

重排结果不应让 GeoGPT 重新生成原文。最终用于字段填充的文本仍必须从 `03_build_chunks.json` 中按 `chunk_id` 反查，保证溯源。

`direct_evidence` 不应因为重排而丢失。重排阶段可以调整顺序，但不能把原本字段标签命中的证据排除出候选集。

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
3. `taxonomic_classification.*` 与 `descriptions.*` 由 GeoGPT 按字段选择相关 ID；程序端回查原文后填入最终模板。

### 7.2 单字段请求

每个字段一次 GeoGPT 调用。prompt 只包含：

1. 当前目标名称；
2. 当前字段名，例如 `material`、`diagnosis`、`occurrence`；
3. 当前字段允许的标签别名；
4. 与该字段相关的候选 chunk / unit ID；
5. 空值规则和证据规则。

prompt 中可以呈现本地候选 chunk 的文本，但模型输出只允许返回 ID 和置信度，不允许复制长原文。

GeoGPT 的字段级输出也不应包含长原文。`value` 不再是文本数组，而是 ID 引用列表；evidence 只需要 `unit_id`，不需要输出 `quote`。程序端根据这些 ID 回查原文，再填入现有最终输出模板：

```json
{
  "field_path": "record.descriptions.material",
  "status": "filled | empty",
  "value_refs": [
    {
      "chunk_id": "document-chunk-0010"
    }
  ],
  "evidence_unit_ids": [
    "unit-xxxx"
  ],
  "confidence": "high | medium | low"
}
```

程序端必须校验：

1. `field_path` 必须等于本次请求的字段；
2. 不允许模型返回其他字段；
3. `value_refs.chunk_id` 和 `evidence_unit_ids` 必须来自当前 evidence pack；
4. 每个 `unit_id` 必须能反查到真实 chunk 文本和坐标；
5. JSON 解析失败时，该字段置空并写 warning；
6. 不允许一个字段失败导致整个目标失败。

回查成功后，程序端根据 `unit_id` 找到对应的 `chunk_id`、`quote`、页码和坐标，并填充现有 `TaxonExtraction` 的 evidence 结构。也就是说，GeoGPT 只负责选择 ID 和给出置信度；长原文由本地数据回查生成，不由模型重复输出。

### 7.3 减少无效调用

不必对每个目标的所有字段都调用 GeoGPT。

只有满足以下条件之一才发起字段填充：

1. `direct_evidence` 中已有该字段命中；
2. 混合检索返回了与该字段关键词相关的候选；
3. 重排后的 chunk 候选包含该字段相关文本。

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
  "confidence": "high | medium | low"
}
```

第一版不预设复杂判定条件。GeoGPT 自行评价当前字段应属于 `high`、`medium` 还是 `low`。程序端只要求输出值必须是这三个枚举之一。

后续如果实际运行显示这种主观评价不够稳定，再增加显式规则或阈值。在那之前，方案不把置信度绑定到 direct evidence、scope context 或 comparison evidence 的固定组合。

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
5. GeoGPT 返回的 chunk ID 或 unit ID 无法在本地回查。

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
packages/pipeline/src/powerpaleontology_pipeline/channels/gemini_recognition.py
packages/pipeline/src/powerpaleontology_pipeline/channels/geogpt_rerank_fill.py
scripts/channel_01_gemini_recognition.py
scripts/channel_02_geogpt_rerank_fill.py
```

先让 Channel 2 临时复用旧的最终抽取逻辑，保证输入输出文件打通。`scripts/` 中的文件只保留参数解析和 channel 调用。

验收：

1. Channel 1 不调用 GeoGPT；
2. Channel 2 不调用 Gemini；
3. 两条通道可以通过 JSON 文件衔接；
4. 旧 `main.py` 和旧 llm_swap 入口进入待删除状态。

### Phase 2.5：Gemini anchor 上下文

修改：

```text
scripts/channel_01_gemini_recognition.py
packages/extraction/src/powerpaleontology_extraction/taxon_recognition.py
packages/extraction/src/powerpaleontology_extraction/mention_location.py
```

实现：

1. 扩展 Gemini prompt，要求 target 返回 `anchor_context.preceding_sentence` 和 `anchor_context.following_sentence`。
2. 扩展 `TaxonRecognitionTarget`，把这两个上下文字段保留到 `04_recognize_taxa.json`。
3. 扩展 `locate_mentions()`：先枚举所有 `verbatim_name` 的精确匹配候选，再对每个候选计算本地上一句和下一句，并归一化空白后与 `anchor_context` 比较。
4. 如果存在上下文匹配的候选，按阅读顺序选择第一个候选作为 anchor；其他候选保持 `is_anchor = false`。
5. 如果上下文无法匹配，回退到当前的第一个精确匹配，并写 `anchor_context_not_matched` warning。
6. 如果存在多个上下文匹配候选，选择阅读顺序第一个，并写 `anchor_context_ambiguous` warning。
7. 不让模型返回或修改 `char_start`、`char_end`、`chunk_id` 或原文。

验收：

1. 旧版 `04_recognize_taxa.json` 没有 `anchor_context` 时仍能继续运行；
2. 有 `anchor_context` 时能跳过非正式出现位置，选择上下文匹配的正式位置；
3. 上下文匹配失败不会中断流程，只会回退并记录 warning；
4. `TaxonMention` 的 schema 不因该需求扩展。

### Phase 3：新增 GeoGPT 重排

新增：

```text
packages/extraction/src/powerpaleontology_extraction/rerank.py
packages/pipeline/src/powerpaleontology_pipeline/channels/geogpt_rerank_fill.py
```

`rerank.py` 只定义 schema、过滤规则和校验逻辑；GeoGPT 调用和 stage 写盘放在 pipeline channel 中。

验收：

1. GeoGPT 只返回 chunk ID 排序和置信度；
2. 不返回大段原文；
3. 程序端校验 scope、rank、top_k 和 chunk ID；
4. 输出 `08_geogpt_rerank.json`。

### Phase 4：替换一次性 JSON 抽取

新增：

```text
packages/extraction/src/powerpaleontology_extraction/field_fill.py
packages/pipeline/src/powerpaleontology_pipeline/channels/geogpt_rerank_fill.py
```

`field_fill.py` 只定义单字段请求、响应、校验和合并逻辑；循环调用和 stage 写盘放在 pipeline channel 中。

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

### Phase 6：迁移最终目录结构

完成上述行为重构后，执行结构迁移：

```text
scripts/common.py                 -> packages/pipeline/... + packages/document/provenance.py
scripts/parse_document.py         -> packages/document/ingestion.py
packages/extraction/body_region.py -> packages/document/region.py
scripts/build_chunks.py           -> packages/document/chunking.py
scripts/write_report.py           -> packages/pipeline/reporting.py
```

同时：

1. 新增 `packages/document/pyproject.toml` 和 `packages/pipeline/pyproject.toml`；
2. 更新根 `pyproject.toml` 的 `pythonpath`；
3. 将 `extraction.serialize_taxon_recognition_chunks` 替换为 `document.serialize_chunks`；
4. 拆分 `packages/extraction/evidence_retrieval.py`；
5. 删除 `scripts/select_body_region.py`、`scripts/locate_mentions.py`、`scripts/build_scopes.py`、`scripts/retrieve_evidence.py`；
6. 确认 `scripts/` 只剩两个 thin CLI。

验收：

1. `scripts.*` 不再被 `packages.*` 导入；
2. `packages/document` 不导入 Gemini/GeoGPT；
3. `packages/extraction` 不写文件；
4. `packages/pipeline` 不复制领域规则；
5. 全部测试和两条通道 CLI 可运行。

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

### 11.2 Gemini 识别与 anchor 上下文测试

使用 fake Gemini Files adapter 验证：

1. 上传的是 `03_build_chunks.json`；
2. 返回目标能解析为 `TaxonRecognition`；
3. `anchor_context` 能保留到 `TaxonRecognitionTarget`；
4. 同名多个出现时，`locate_mentions` 选择上下文匹配的位置标记 `is_anchor = true`；
5. 上下文无法匹配时回退到首个精确匹配并写 warning；
6. 缺失 `anchor_context` 时保持旧的首次精确匹配行为；
7. 不调用 GeoGPT。

### 11.3 GeoGPT 重排测试

使用 fake GeoGPT adapter 验证：

1. 正常排序时按 GeoGPT 顺序输出；
2. 未知 chunk ID 被丢弃；
3. 非法输出回退到检索排序；
4. 回退时重排结果标记为 `low`；
5. 超过 `top_k` 的输出被截断。

### 11.4 字段填充测试

使用 fake GeoGPT adapter 验证：

1. 一次只请求一个字段；
2. `field_path` 不匹配时拒绝；
3. chunk ID 或 unit ID 不在当前 evidence pack 时拒绝；
4. 单字段 JSON 失败不影响其他字段；
5. 合并后的结果能通过 `TaxonExtraction` 校验。

## 12. 验收标准

重构完成后，项目应满足：

1. 实体识别只有 Gemini 一个入口；
2. GeoGPT 不再参与实体识别；
3. GeoGPT 不再一次性输出完整总结 JSON；
4. GeoGPT 的职责限定为重排 chunks、选择 chunk / unit ID、评价置信度；
5. 每个字段都有独立失败状态，不会因单字段失败导致整篇文档失败；
6. 每个非空字段都有可溯源 evidence；
7. Channel 1 与 Channel 2 可以在不同网络环境中分别运行；
8. 正文区间从 `Introduction` 后的第一个 heading block 开始；
9. Gemini 只返回 target 的 anchor 上下文，不返回 `chunk_id`、`char_start` 或 `char_end`；
10. `TaxonMention.is_anchor` 仍由本地定位确定，并优先使用上下文匹配结果。

## 13. 风险与控制

| 风险 | 控制方式 |
|---|---|
| 字段逐个调用会增加请求数 | 只对有候选证据的字段调用；可按 `scope_id + field_path + evidence_hash` 缓存 |
| GeoGPT 重排仍可能输出非法 JSON | 只要求返回 ID 列表；失败时回退检索顺序并降低置信度 |
| ID 引用可能跨目标 | 程序端禁止跨 scope；ID 必须能在当前 evidence pack 中回查 |
| Gemini 识别结果变化会影响后续阶段 | 修改正文区间后必须重新运行 Channel 1 和 Channel 2 |
| Gemini 返回的 anchor 上下文可能复制错误 | 上下文只用于选择 anchor，不用于生成原文；本地匹配失败时回退首个精确匹配并写 warning |
| 置信度评价主观 | 第一版由 GeoGPT 自行输出枚举值；后续需要时再补充显式规则 |

## 14. 推荐默认策略

第一阶段落地时建议采用保守配置：

1. Gemini 只识别实体；
2. GeoGPT 重排失败时回退检索顺序，不中断流程；
3. 字段填充失败时字段置空，不中断目标；
4. `low confidence` 只标记 `needs_review`，不自动删除结果；
5. 先对 `DESCRIPTION_FIELDS` 逐字段调用，验证稳定后再扩展到全部阶元字段；
6. Gemini 的 `anchor_context` 只用于本地 anchor 选择，匹配失败时回退首个精确匹配。

这样可以优先解决当前最大的问题：GeoGPT 一次性大 JSON 输出不稳定。
