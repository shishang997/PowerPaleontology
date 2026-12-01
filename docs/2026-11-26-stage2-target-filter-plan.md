# Stage 2 目标过滤与 Stage 3 复查方案

## 1. 背景与目标

6.pdf 的两阶段识别结果说明 Stage 1 已经能把大部分正文限定到 formal treatment 区，但 Stage 2 仍会把以下几类名称当成目标：

- Remarks 里用于比较的其他类群；
- 同物异名、旧组合、早期记录；
- 当前目标的 type species；
- 历史文献中的化石记录；
- 图注或地层列表中的普通 mention；
- 只作为句子主语或宾语出现、但没有独立 treatment 的类群。

本次只修改 Stage 2 prompt，并新增 Stage 3 复查。不修改 Stage 1、chunker、`_markdown_to_blocks()`、scope 构建、证据检索或抽取 prompt。

目标：

1. 提高 `verbatim_name` 的准确率；
2. 不牺牲 formal target 的覆盖率；
3. 保留现有 `verbatim_name` 精确回找机制；
4. 不让模型返回 `char_start` / `char_end`；
5. 不引入模糊匹配或自动改写名称。

## 2. 总体流程

修改后的识别流程仍是纯名称识别，不返回字符位置：

```text
Stage 1  正式分类学处理区分类
   ↓
Stage 2  从 formal treatment chunks 中提取候选 target taxa
   ↓
本地构建候选 occurrence contexts
   ↓
Stage 3  逐候选复查：是本文 formal target，还是比较/异名/旧记录/普通 mention
   ↓
过滤后的候选进入 parse_taxon_recognition
   ↓
本地精确回找 verbatim_name
   ↓
scope 构建
```

Stage 2 负责召回，Stage 3 负责精度。Stage 3 不是重新抽取名称，而是只对 Stage 2 已经给出的候选做保留或拒绝判断。

## 3. Stage 2 prompt 修改

修改位置：

```text
packages/extraction/src/powerpaleontology_extraction/taxon_recognition.py
_FORMAL_TAXON_PROMPT_HEADER
```

在现有 prompt 中加入更明确的 target / non-target 边界，并扩充 few-shot。

### 3.1 新增 TARGET DEFINITION

建议加入以下规则：

```text
A target taxon is a taxon that this paper formally treats as one of its study taxa.

A taxon is a target if either condition is true:
1. It has a formal taxonomic heading, such as "Genus X Author, year",
   "X Author sp. nov.", "X (Author, year)", or "X cf. Y Author, year".
2. It has its own dedicated treatment block, even without a binomial heading.
   Dedicated treatment blocks include Type species, Type material, Etymology,
   Material, Measurements, Diagnosis, Description, Remarks, Occurrence,
   Stratigraphic and geographic range, or Figures.
```

同时加入排除规则：

```text
Do not return a taxon only because it appears in one of these places:
- a comparison inside Remarks;
- a synonymy list or old combination;
- an older literature record;
- the type species citation of another target;
- a figure caption;
- a locality, stratigraphic, or occurrence list;
- a historical introduction or discussion paragraph.

If a taxon has a formal heading or dedicated treatment elsewhere, return it once
using the formal heading. If it appears only as a comparison or historical record,
do not return it.
```

这条规则很关键：Remarks 本身可以是目标的 dedicated treatment，但 Remarks 中出现的其他类群不是目标。因此不能简单写成“Remarks 里的名称都不是 target”。

### 3.2 新增 few-shot

在现有 few-shot 后加入以下正例和反例。

正例 1，正式属级标题：

```text
TEXT
"Genus Valamunida Klompmaker and Robins nov."
OUTPUT TARGET
"Genus Valamunida Klompmaker and Robins nov."
```

正例 2，正式种级标题并去掉图号：

```text
TEXT
"Valamunida haeggi Klompmaker and Robins sp. nov. Figs. 21, 22."
OUTPUT TARGET
"Valamunida haeggi Klompmaker and Robins sp. nov."
```

正例 3，open nomenclature 目标：

```text
TEXT
"?Tellina sp."
OUTPUT TARGET
"?Tellina sp."
```

反例 1，同物异名 / 旧组合：

```text
TEXT
"Galathea spitzbergica n. sp.; Gripp 1927: 33, pl. 7.16,7.17."
OUTPUT TARGET
none
REASON
This is an old synonymic combination, not the current formal target name.
```

反例 2，比较对象：

```text
TEXT
"Remarks.—Yoldiella philippiana (Nyst, 1843) is the most similar species to
Y. spitsbergensis Amano sp. nov."
OUTPUT TARGET
none
REASON
"Yoldiella philippiana" is only a comparison taxon. The target is
"Yoldiella spitsbergensis Amano sp. nov."
```

反例 3，另一个目标的 type species：

```text
TEXT
"Type species: Malletia chilensis Des Moulins, 1832; Recent, Pacific off Chile."
OUTPUT TARGET
none
REASON
This is the type species citation for the genus treatment, not a target taxon
of this paper.
```

反例 4，历史文献记录：

```text
TEXT
"The first actinopterygian was described as a fossil bowfin, Pseudamia heintzi,
by Lehman (1951)."
OUTPUT TARGET
none
REASON
This is a prior literature record, not a taxon treated in this paper.
```

反例 5，段落中的普通比较对象：

```text
TEXT
"The species clearly does not belong to Inoperna (cf. Hryniewicz et al. 2016),
which has external ornament of commarginal corrugations."
OUTPUT TARGET
none
REASON
"Inoperna" is only used to compare or exclude the current specimen.
```

### 3.3 Stage 2 输出 schema

Stage 2 输出 schema 保持不变：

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

仍然不返回 `chunk_id`、`char_start`、`char_end` 或句子文本。

## 4. Stage 3 复查设计

Stage 3 用于减少 Stage 2 中残留的 comparison、synonymy、old record、type species 和普通 mention。它不是第三次抽取，而是候选复核。

### 4.1 触发位置

在 `scripts/recognize_taxa.py` 中，Stage 2 所有批次完成后，先本地构建候选列表和 occurrence contexts，再调用 Stage 3。过滤完成后再进入 `parse_taxon_recognition()`。

### 4.2 候选构建

对 Stage 2 的 `raw_targets` 做本地去重：

- key 使用精确的 `verbatim_name`；
- 保留第一次出现的 `scientific_name` 和 `taxon_level`；
- 不做模糊合并；
- 不改写名称。

每个候选生成：

```json
{
  "candidate_id": "string",
  "verbatim_name": "string",
  "scientific_name": "string",
  "taxon_level": "string"
}
```

`candidate_id` 建议用 `verbatim_name` 的稳定哈希生成，例如取 `sha256(verbatim_name.encode("utf-8")).hexdigest()[:16]`。模型只回传 `candidate_id`，不回传名称，避免模型改写 `verbatim_name`。

### 4.3 occurrence contexts 构建

对每个候选的 `verbatim_name` 在所有 chunks 中做精确字符串搜索。

每个精确命中生成一个 occurrence context。context 至少包含：

```json
{
  "chunk_seq": 0,
  "block_type": "heading|text|figure",
  "section": "string or null",
  "text": "chunk text"
}
```

为了让模型判断该名称是正式标题还是段落中的主语/宾语，建议包含候选命中 chunk 的前后各 2 个 chunks，即最多 5 个 chunks 的局部窗口。窗口内按阅读顺序排序。

构建规则：

- 不计算 `char_start` / `char_end`；
- 不做模糊匹配；
- 不用向量检索扩充 context；
- 不把全文发给 Stage 3；
- 如果 prompt 超过上限，按候选分批；
- 若单个候选的 context 超过上限，优先保留包含较短标题样文本的 context，其次保留靠前 context。

### 4.4 Stage 3 prompt

新增 prompt 构建函数：

```python
build_target_review_prompt(review_items)
```

`review_items` 是 Stage 3 输入，结构示例：

```json
{
  "candidates": [
    {
      "candidate_id": "c1234567890",
      "verbatim_name": "Yoldiella philippiana (Nyst, 1843)",
      "occurrences": [
        {
          "occurrence_index": 0,
          "chunks": [
            {
              "chunk_seq": 149,
              "block_type": "text",
              "section": "Systematic palaeontology",
              "text": "..."
            }
          ]
        }
      ]
    }
  ]
}
```

Stage 3 prompt 核心要求：

```text
You are reviewing candidate taxa extracted from a paleontological paper.

For each candidate, decide whether the paper formally treats that taxon as one
of its study targets.

Use only the provided occurrence contexts. Do not use prior knowledge.

Strong evidence for a target:
- formal taxonomic heading;
- dedicated treatment such as Type material, Etymology, Material,
  Diagnosis, Description, Occurrence, or Stratigraphic and geographic range.

Strong evidence against a target:
- comparison inside another taxon's Remarks;
- synonymy or old combination;
- older literature record;
- type species citation of another target;
- figure-caption-only mention;
- locality or stratigraphic list mention;
- mention only as the subject or object of a sentence without its own
  formal heading or dedicated treatment.

If a candidate has a formal heading or dedicated treatment elsewhere, keep it.
Do not reject it only because it also appears in a comparison sentence.
If uncertain, return not_target.
```

### 4.5 Stage 3 输出 schema

Stage 3 只输出判断，不输出新名称和字符位置：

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

字段含义：

| 字段 | 说明 |
|---|---|
| `candidate_id` | 必须等于输入中的 `candidate_id` |
| `verdict` | `formal_target` 保留，`not_target` 拒绝 |
| `evidence_role` | 便于本地审计和 debug，不参与合并 |

### 4.6 Stage 3 解析与过滤规则

新增解析函数：

```python
parse_target_review(raw_response, review_items)
```

解析规则：

1. 只接受输入中存在的 `candidate_id`；
2. 未知 `candidate_id` 写 warning；
3. 重复 `candidate_id` 只接受第一条；
4. `verdict` 只接受 `formal_target` 和 `not_target`；
5. `evidence_role` 不在枚举内时写 warning，但不影响 verdict；
6. `formal_target` 的候选保留；
7. `not_target` 的候选从 Stage 2 输出中删除；
8. 所有被删除候选写入可追踪 warning。

建议 warning code：

```text
stage3_rejected_not_target
stage3_unknown_candidate_id
stage3_invalid_review
```

### 4.7 错误处理

Stage 3 失败时不应静默退回 Stage 2 全量结果，否则会重新引入大量 false positives。

建议行为：

- 每批 Stage 3 最多重试 2 次；
- 仍无法解析时抛出明确异常；
- 异常信息包含批次号和解析错误；
- 不使用模糊匹配兜底。

### 4.8 可选增强：anchor 复核

第一版可以先不修改 `locate_mentions()`。Stage 3 只负责过滤候选。

如果后续发现“同一名称在正式标题前已经作为普通 mention 出现，导致第一个精确命中被选成 anchor”的问题，再做第二期增强：

- Stage 3 输出增加 `anchor_occurrence_index`；
- 该 index 指向本地构建的 occurrence 列表中的第几个精确命中；
- 本地把该 occurrence 用于 anchor，而不是默认第一个命中；
- 模型仍不返回 `char_start` / `char_end`。

该增强不应放在第一版，因为它会改变 `locate_mentions()` 的接口，扩大本次修改范围。

## 5. 代码落点

### 5.1 `taxon_recognition.py`

修改：

```text
_FORMAL_TAXON_PROMPT_HEADER
```

新增：

```text
_TARGET_REVIEW_PROMPT_HEADER
build_target_review_prompt()
parse_target_review()
```

### 5.2 `scripts/recognize_taxa.py`

新增：

```text
candidate review context builder
Stage 3 batching
Stage 3 retry
Stage 3 filtering
```

修改 `recognize_taxa()` 的后半段：

```text
Stage 2 raw targets
   ↓
本地构建 Stage 3 review inputs
   ↓
调用 Stage 3
   ↓
过滤 raw targets
   ↓
parse_taxon_recognition()
```

### 5.3 `packages/extraction/src/powerpaleontology_extraction/__init__.py`

导出新函数：

```python
build_target_review_prompt
parse_target_review
```

## 6. 明确不修改的内容

为避免范围扩散，本次不做以下修改：

- 不修改 Stage 1 prompt；
- 不修改 `_markdown_to_blocks()`；
- 不修改单 block chunker；
- 不修改 scope 构建规则；
- 不修改证据检索；
- 不修改 Gemini 抽取 prompt；
- 不修改 `verbatim_name` 的本地精确匹配；
- 不引入 `char_start` / `char_end` 的模型输出；
- 不引入模糊名称匹配。

## 7. 验证方案

使用 6.pdf 的现有中间产物验证，不重新解析 PDF。

### 7.1 对照组

保留当前 Stage 2 输出，直接加入 Stage 3，观察 Stage 3 能过滤多少 false positives。

### 7.2 实验组

同时启用：

1. Stage 2 few-shot 和 target definition 更新；
2. Stage 3 复查。

### 7.3 期望改善

以下 6.pdf 中已确认的 false positives 应被删除或显著减少：

```text
Cylichna striatella Shumard, 1861
Malletia chilensis Des Moulins, 1832
Leda corpulenta Dall, 1881
Neilonella alleni Amano and Jenkins, 2017
Yoldiella philippiana (Nyst, 1843)
Yoldiella nielsenii Schnetler, 2001
Yoldiella dortea Heinberg, 1989
Venus islandica Linnaeus, 1767
Tellinimera scitula (Meek and Hayden, 1856)
Tellinimera kauffmani Marincovich, 1993
Xylophaga elegantula Meek and Hayden, 1858
Galathea spitzbergica n. sp.; Gripp 1927: 33, pl. 7.16,7.17.
Pseudamia heintzi
Amia sp.
Eutrichiurides
```

以下容易误杀的 true targets 必须保留：

```text
Genus Neoliothyrina Sahni, 1925
Genus Globularia Swainson, 1840
?Malletia sp.
Neilonella sp.
Genus ?Mytilus Linnaeus, 1758
Inoperna plenicostata (Anderson, 1970)
Genus ?Pleuromya Agassiz, 1842
Genus Cyrtodaria Reuss, 1801
```

### 7.4 稳定性测试

对 6.pdf 至少连续运行 3 次 Stage 2 + Stage 3，统计：

```text
精确命中目标数 / 期望目标数
精确命中输出数 / 唯一输出数
被 Stage 3 拒绝候选数
被误删 true target 数
```

验收标准建议：

- true target 覆盖率不低于当前结果；
- Stage 3 不删除 7.3 中列出的 true targets；
- 7.3 中列出的 false positives 至少减少 80%；
- 所有被删除候选都有 `stage3_rejected_not_target` warning。

## 8. 风险与约束

### 风险 1：Stage 3 误删 open nomenclature target

open nomenclature 目标可能没有完整双名标题，但有独立的 Material、Figures、Description 或 Occurrence。Stage 3 prompt 必须把这种情况保留为 `formal_target`。

### 风险 2：Remarks 中的目标被误判

一个目标自己的 Remarks 是 dedicated treatment。Stage 3 不能因为名称出现在 Remarks 里就拒绝。只有当该名称是另一个目标 Remarks 中的比较对象时才拒绝。

### 风险 3：上下文窗口不足

如果 Stage 3 只看到候选所在 chunk，可能无法判断该名称是标题、比较对象还是旧记录。因此建议给每个 occurrence 带前后 2 个 chunks。

### 风险 4：模型改写名称

Stage 3 只返回 `candidate_id` 和 verdict，不返回 `verbatim_name`。本地根据 `candidate_id` 映射回原始候选，避免模型改写。

## 9. 结论

第一层用 Stage 2 few-shot 建立清晰的 target / non-target 边界，第二层用 Stage 3 对候选做基于局部上下文的复查。这样可以在不返回字符位置、不使用模糊匹配、不改变现有 scope 机制的前提下，降低比较项、异名、旧记录和普通 mention 被误判为 target 的比例。
