# 四阶段 Target 识别重构方案

- 日期：2026-11-28
- 范围：`recognize_taxa()` 识别阶段
- 状态：方案设计，未实施

## 1. 背景与问题

当前识别流程实际上是：

```text
Stage 1  正式分类学处理区分类
Stage 2  严格 target 提取
Stage 3  候选 target 复查
内联逻辑  过滤 + warning + parse_taxon_recognition()
```

存在三个问题：

1. Stage 2 同时承担“候选提取”和“最终判断”，prompt 偏严格，导致模型在不确定时直接省略候选，覆盖率下降。
2. Stage 3 的 `If uncertain, return not_target` 规则过于保守，会误删部分真目标。
3. Stage 3 之后的过滤、warning 合并、结构化输出逻辑还留在 `recognize_taxa()` 主流程中，职责不清晰。

本方案将原 Stage 2 拆分为两个阶段，并把后续落地逻辑独立成 Stage 4：

```text
Stage 1  正式分类学处理区分类
Stage 2  高召回候选提取
Stage 3  最终 target 判断
Stage 4  判决落地 / 过滤 / warning / 结构化输出
```

## 2. 目标

1. Stage 2 只负责高召回候选提取，不再承担最终 target 判断。
2. Stage 3 只根据 Stage 2 给出的候选和本地精确命中的上下文做终审。
3. Stage 4 只做本地确定性处理，不调用模型。
4. 保留 `verbatim_name` 精确回找机制。
5. 不引入模糊匹配。
6. 不让模型返回 `char_start` / `char_end`。
7. 不改变 `TaxonRecognition` 对外数据结构。
8. 不修改 Stage 1 prompt、chunker、scope 构建、证据检索和 Gemini 抽取 prompt。

## 3. 总体流程

```text
chunk_items
   ↓
Stage 1  正式分类学处理区分类
   ↓ formal_chunk_items
Stage 2  高召回候选提取
   ↓ raw_candidates
本地构建 candidate occurrence contexts
   ↓ review_items
Stage 3  最终 target 判断
   ↓ verdicts + review_warnings
Stage 4  判决落地 / 过滤 / warning / 结构化输出
   ↓ TaxonRecognition
```

`recognize_taxa()` 的对外签名保持不变：

```python
def recognize_taxa(
    *,
    document_id: str,
    source_path: str,
    chunk_items: Sequence[Mapping[str, Any]],
    geogpt_adapter: GeoGPTCompleter,
    classifications: Mapping[Any, str] | None = None,
) -> TaxonRecognition:
```

`classifications` 参数继续保留，用于复用已有 Stage 1 结果。

## 4. Stage 1：正式分类学处理区分类

### 4.1 职责

判断每个 chunk 是否属于正式分类学处理区：

```text
formal_treatment
not_formal_treatment
```

### 4.2 输入

```json
[
  {
    "chunk_seq": 0,
    "block_type": "text",
    "section": "Systematic palaeontology",
    "text": "..."
  }
]
```

### 4.3 输出

```json
{
  "chunks": [
    {
      "chunk_seq": 0,
      "classification": "formal_treatment|not_formal_treatment"
    }
  ]
}
```

### 4.4 修改范围

Stage 1 prompt 和解析逻辑保持不变。

继续使用：

```python
build_chunk_classification_prompt()
parse_chunk_classification()
_classify_formal_chunks()
```

## 5. Stage 2：高召回候选提取

### 5.1 职责变化

原 Stage 2 的任务是：

```text
Return every distinct formal target taxon represented by these chunks.
```

这会让模型做最终判断，导致覆盖率偏低。

新 Stage 2 的任务是：

```text
Return every taxon that may be a formal target taxon represented by these chunks.
```

Stage 2 只负责高召回，不负责终审。

### 5.2 输入

Stage 1 输出的 `formal_treatment` chunks。

### 5.3 输出 schema

为避免扩大改动，Stage 2 输出 schema 继续沿用当前结构：

```json
{
  "targets": [
    {
      "verbatim_name": "string",
      "scientific_name": "string",
      "taxon_level": "genus|species|subspecies|variety|form|open_nomenclature"
    }
  ]
}
```

这里的 `targets` 在 Stage 2 语义上应理解为 `raw_candidates`。字段名暂不修改，避免影响现有函数和数据模型。

### 5.4 Stage 2 prompt 修改建议

建议将 `_FORMAL_TAXON_PROMPT_HEADER` 改为高召回候选提取 prompt，核心规则如下：

```text
TASK
Return every taxon that may be a formal target taxon represented by these chunks.

This is a high-recall candidate extraction step. Another review stage will later
remove comparison taxa, synonymy records, old literature records, type-species
citations, and incidental mentions.

HIGH-RECALL RULES
- If a taxon has a formal taxonomic heading, you MUST return it.
- If a taxon has its own dedicated treatment block, you MUST return it.
- Dedicated treatment blocks include Type species, Type material, Etymology,
  Material, Measurements, Diagnosis, Description, Remarks, Occurrence,
  Stratigraphic and geographic range, or Figures.
- If the same taxon appears both in a formal heading and in a comparison sentence,
  return the formal heading form.
- It is better to return an extra candidate than to miss a formal target.

ALLOWED CANDIDATE LEVELS
Return only genus-, species-, subspecies-, variety-, form-, or
open-nomenclature-level candidates.
Do not return Order, Family, Superfamily, or other higher ranks.

VERBATIM FORMAT RULES
- verbatim_name must be copied character by character from the chunk text.
- Return the most formal heading form available in the provided chunks.
- Do not include figure captions, page numbers, plate numbers, synonymy lists,
  or whole paragraphs.
- Keep "Genus", "sp.", "cf.", "aff.", author/year, and punctuation exactly.
```

### 5.5 few-shot 策略

Stage 2 可以保留少量反例，但不应让反例主导判断。建议 few-shot 比例调整为：

- 多个正例：formal heading、open nomenclature target、dedicated treatment；
- 少量反例：synonymy / old record / type species citation；
- 明确说明这些反例主要供模型理解候选边界，不确定时仍应返回。

推荐正例包括：

```text
Genus X Author, year
X Author sp. nov.
X (Author, year)
X cf. Y Author, year
?X sp.
```

### 5.6 批处理

继续使用现有 `_batch_by_prompt()` 和：

```python
MAX_RECOGNITION_PROMPT_CHARS = 8_000
```

不修改批处理策略。

## 6. Stage 3：最终 target 判断

### 6.1 职责

Stage 3 是终审阶段，不负责提取新候选，也不负责修正名称。

它只回答一个问题：

```text
这个 Stage 2 候选是否是本文的 formal target？
```

### 6.2 输入

对每个 Stage 2 候选，本地构造精确命中的 occurrence context。

每个候选包含：

```json
{
  "candidate_id": "string",
  "verbatim_name": "string",
  "scientific_name": "string",
  "taxon_level": "string",
  "occurrences": [
    {
      "occurrence_index": 0,
      "focus_chunk_seq": 123,
      "chunks": [
        {
          "chunk_seq": 121,
          "block_type": "text",
          "section": "Systematic palaeontology",
          "text": "..."
        }
      ]
    }
  ]
}
```

继续使用现有规则：

- `candidate_id` 由 `verbatim_name` 的稳定哈希生成；
- 本地精确搜索 `verbatim_name`；
- 最多检查 3 个 occurrence；
- 每个 occurrence 带前后各 2 个 chunks；
- prompt 批大小上限继续使用 `MAX_STAGE3_PROMPT_CHARS = 12_000`。

### 6.3 输出 schema

Stage 3 输出 schema 保持不变：

```json
{
  "reviews": [
    {
      "candidate_id": "string",
      "verdict": "formal_target|not_target",
      "evidence_role": "formal_heading|dedicated_treatment|comparison|synonymy_or_old_record|type_species_only|figure_caption|incidental_mention|unknown"
    }
  ]
}
```

Stage 3 不返回：

- 新的 `verbatim_name`；
- `scientific_name`；
- `chunk_id`；
- `char_start`；
- `char_end`；
- 自然句。

### 6.4 Stage 3 prompt 修改建议

将 `_TARGET_REVIEW_PROMPT_HEADER` 的判断规则从：

```text
If uncertain, return not_target.
```

改为：

```text
DECISION RULE
Return formal_target if at least one occurrence shows a formal taxonomic heading
or a dedicated treatment block.

Return not_target only if all provided occurrences show non-target evidence, such
as comparison, synonymy, old literature record, type-species citation, figure
caption, locality/stratigraphic list, or incidental mention.

A candidate's own Remarks can be dedicated treatment.
Do not reject a candidate only because it also appears in a comparison sentence.
```

核心目标证据仍然是：

```text
formal taxonomic heading
dedicated treatment block
```

核心非目标证据包括：

```text
comparison inside another taxon's Remarks
synonymy or old combination
older literature record
type species citation of another target
figure caption only
locality, stratigraphic, or occurrence list only
incidental mention only
```

### 6.5 Stage 3 的边界

Stage 3 不能找回 Stage 2 已经漏掉的候选。

因此 Stage 2 必须高召回，Stage 3 才能专注于精度。

## 7. Stage 4：判决落地 / 过滤 / warning / 结构化输出

### 7.1 职责

Stage 4 是纯本地阶段，不调用模型。

它接收：

- Stage 2 的 `raw_candidates`；
- Stage 3 的 `verdicts`；
- Stage 3 的 `review_warnings`。

它输出最终的：

```python
TaxonRecognition
```

### 7.2 处理步骤

Stage 4 按以下顺序处理：

1. 根据 `verbatim_name` 重新计算 `candidate_id`。
2. 只保留 Stage 3 判定为 `formal_target` 的候选。
3. 对 `not_target` 候选写入 warning。
4. 对缺失 review 的候选写入 warning。
5. 对未知 `candidate_id`、重复 review、非法 verdict 使用现有 warning 机制处理。
6. 对保留候选调用现有 `parse_taxon_recognition()`。
7. 合并 parse warnings 和 Stage 3 warnings。
8. 返回 `TaxonRecognition`。

### 7.3 过滤规则

| Stage 3 结果 | Stage 4 行为 |
|---|---|
| `formal_target` | 保留候选 |
| `not_target` | 删除候选，写入 `stage3_rejected_not_target` |
| 缺失 review | 删除候选，写入 `stage3_rejected_not_target`，原因标记为 `missing review` |
| 未知 `candidate_id` | 忽略该 review，写入 `stage3_unknown_candidate_id` |
| 重复 review | 只接受第一条，写入 `stage3_invalid_review` |
| 非法 `verdict` | 忽略该 review，写入 `stage3_invalid_review` |
| 非法 `evidence_role` | 不影响 verdict，写入 `stage3_invalid_review` |

### 7.4 同名合并

Stage 2 改为高召回后，可能出现同一个 `scientific_name` 对应多个 `verbatim_name` 的情况。

Stage 4 在调用 `parse_taxon_recognition()` 前，应对已通过 Stage 3 的候选做确定性归并：

1. 使用现有规则归一化 `scientific_name`：

   ```python
   " ".join(scientific_name.casefold().split())
   ```

2. 同一 normalized `scientific_name` 只保留一个候选。
3. 选择优先级如下：
   1. Stage 3 `evidence_role == "formal_heading"`；
   2. Stage 3 `evidence_role == "dedicated_treatment"`；
   3. 其他 `evidence_role`；
   4. Stage 2 中较早出现的候选；
   5. 必要时使用 `verbatim_name` 的稳定字典序作为最后 tie-break。
4. 被舍弃的重复候选写入 `duplicate_target_merged` warning。

这样可以避免高召回 Stage 2 把句子中的短形式排在正式标题形式之前，导致最终 `verbatim_name` 变差。

### 7.5 禁止事项

Stage 4 禁止：

- 调用模型；
- 模糊匹配 `verbatim_name`；
- 修改 `verbatim_name`；
- 根据外部知识判断分类单元；
- 自动把 comparison 形式重写成 formal heading 形式。

## 8. 代码落点

### 8.1 `packages/extraction/src/powerpaleontology_extraction/taxon_recognition.py`

修改：

```python
_FORMAL_TAXON_PROMPT_HEADER
_TARGET_REVIEW_PROMPT_HEADER
```

将：

- `_FORMAL_TAXON_PROMPT_HEADER` 改为 Stage 2 高召回候选提取 prompt；
- `_TARGET_REVIEW_PROMPT_HEADER` 改为 Stage 3 最终 target 判断 prompt。

不修改：

- `TaxonRecognition`
- `TaxonRecognitionTarget`
- `TaxonMention`
- `RecognitionWarning`
- `parse_taxon_recognition()`
- `parse_target_review()`

### 8.2 `scripts/recognize_taxa.py`

建议把 `recognize_taxa()` 主流程拆成四个明确的 helper：

```python
def _classify_formal_chunks(...):
    ...  # Stage 1，保持现状


def _extract_candidate_targets(...):
    ...  # Stage 2，高召回候选提取


def _review_candidate_targets(...):
    ...  # Stage 3，最终 target 判断


def _apply_target_verdicts(...):
    ...  # Stage 4，判决落地 / 过滤 / warning / 结构化输出
```

`recognize_taxa()` 只负责编排：

```python
stage1_classifications = (
    _classify_formal_chunks(...)
    if classifications is None
    else _normalise_classifications(classifications)
)

formal_chunk_items = [
    item
    for item in all_chunk_items
    if stage1_classifications.get(item["chunk_seq"]) == "formal_treatment"
]

raw_candidates = _extract_candidate_targets(
    formal_chunk_items=formal_chunk_items,
    geogpt_adapter=geogpt_adapter,
)

verdicts, review_warnings = _review_candidate_targets(
    raw_candidates=raw_candidates,
    chunk_items=all_chunk_items,
    geogpt_adapter=geogpt_adapter,
)

recognition = _apply_target_verdicts(
    raw_candidates=raw_candidates,
    verdicts=verdicts,
    review_warnings=review_warnings,
    chunk_items=all_chunk_items,
    document_id=document_id,
    source_path=source_path,
)

return recognition
```

### 8.3 导出

`packages/extraction/src/powerpaleontology_extraction/__init__.py` 不需要新增导出。

继续只导出：

```python
build_chunk_classification_prompt
build_formal_taxon_prompt
build_target_review_prompt
parse_chunk_classification
parse_target_review
parse_taxon_recognition
```

函数名 `build_formal_taxon_prompt()` 暂不重命名，避免扩大 API 变化。它的 docstring 可以改为“Stage 2 high-recall candidate extraction”。

## 9. 调试与测试

### 9.1 现有测试

继续使用 6.pdf 的 debug 中间产物测试，不重新解析 PDF。

测试输入：

```text
data/output/debug/03_build_chunks.json
data/output/debug/04_stage1_classifications.json
```

测试命令保持：

```bash
python tests/test_stage3_target_filter_real_debug.py
```

文件名中的 `stage3` 可以暂时不改，避免额外改动。后续如需要，可另开测试重命名任务。

### 9.2 评估指标

继续统计：

| 指标 | 定义 |
|---|---|
| `verbatim_name` 命中率 | 能在 chunks 中精确回找的输出 / 唯一输出 |
| 覆盖率 | 命中的期望 formal target / 全部期望 formal target |
| 准确率 | 命中的期望 formal target / 唯一输出 |
| Stage 3 拒绝数 | `stage3_rejected_not_target` warning 数 |
| 误删目标数 | 被拒绝但属于期望 formal target 的数量 |

### 9.3 验收标准

建议目标：

1. Stage 2 高召回后，期望 formal target 的覆盖率不低于当前结果；
2. Stage 3 不删除已知的 open nomenclature formal target；
3. 最终准确率保持在 90% 以上；
4. 所有被删除候选都有可追踪 warning；
5. Stage 4 不调用模型；
6. `verbatim_name` 不允许模糊修正；
7. 后续 `locate_mentions()`、scope 构建、证据检索输出结构不变。

## 10. 风险与约束

### 风险 1：Stage 2 高召回导致候选数增加

Stage 3 的调用量和 prompt 长度会上升。

缓解方式：

- 继续使用 Stage 1 过滤；
- 保持 Stage 3 最多 3 个 occurrence；
- 保持局部上下文窗口为前后 2 个 chunks；
- 按 prompt 字符数分批。

### 风险 2：Stage 3 仍可能误删真目标

即使修改 decision rule，模型仍可能误判。

缓解方式：

- 所有拒绝写入 warning；
- 测试时检查误删名单；
- 不使用 `if uncertain, return not_target`；
- 只要有一个 occurrence 提供 formal heading 或 dedicated treatment，就保留。

### 风险 3：同名候选选择错误

Stage 2 可能返回同一类群的短形式和正式标题形式。

缓解方式：

- Stage 2 优先返回 formal heading 形式；
- Stage 4 按 Stage 3 `evidence_role` 做确定性归并；
- 被舍弃候选写入 warning。

### 风险 4：模型输出非法字段

Stage 2 可能输出非法 `taxon_level` 或缺失字段。

缓解方式：

- Stage 4 不自行修复；
- 继续由 `parse_taxon_recognition()` 校验；
- 非法项写入 warning 并丢弃。

## 11. 实施清单

实施时应按以下顺序修改：

1. 修改 `_FORMAL_TAXON_PROMPT_HEADER`，改为高召回候选提取。
2. 修改 `_TARGET_REVIEW_PROMPT_HEADER`，改为 final target judgment。
3. 从 `recognize_taxa()` 中抽出 Stage 2 helper：`_extract_candidate_targets()`。
4. 保留或整理 Stage 3 helper：`_review_candidate_targets()`。
5. 新增 Stage 4 helper：`_apply_target_verdicts()`。
6. 将 `recognize_taxa()` 改为四阶段编排。
7. 保持函数签名和 `TaxonRecognition` 数据结构不变。
8. 运行现有 6.pdf debug 测试。
9. 检查覆盖率、准确率、误删目标和 warning。

## 12. 结论

本方案的核心是重新划分职责：

```text
Stage 1  找正式分类学处理区
Stage 2  高召回找候选
Stage 3  对候选做最终 target 判断
Stage 4  本地落地判决、过滤、写 warning、生成结构化输出
```

这样可以避免 Stage 2 因终审压力导致漏检，也能让 Stage 3 专注降低 false positives，同时保证 Stage 4 的行为完全可审计和可复现。
