# GeoGPT 目标类群 prompt 优化方案

## 1. 背景问题

当前识别结果返回了 18 个目标，但本文真正的 formal target taxa 只有 5 个：

1. `Genus Claraia Bittner, 1901`
2. `Claraia concentrica (Yabe, 1928)`
3. `Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966`
4. `Genus Eumorphotis Bittner, 1901`
5. `Eumorphotis sp. cf. E. multiformis Bittner`

当前结果的问题不是本地定位失败，而是目标识别阶段把大量普通 mention 也当成了 target。  
随后跨批合并时，同一个 `scientific_name` 采用 first-wins 规则，导致后面的正式 target heading 被前面的短形式或非目标形式吞掉。

## 2. 已做的 GeoGPT 多轮 prompt 测试

为了确认问题来源，我用同一组具有代表性的 chunk 做了多轮对照实验。

### 2.1 测试输入

使用的 chunk 序号：

```text
2, 3, 11, 14, 19, 22, 41, 51, 53, 63, 75
```

这组 chunk 同时包含：

- 正式 target heading；
- 引言和地层部分里的普通 fossil list；
- occurrence / comparison / figure caption 类 mention；
- prior literature 类 mention。

因此适合测试 prompt 能否区分 target heading 和 incidental mention。

### 2.2 第一轮测试

| Prompt 方案 | 结果 | 结论 |
|---|---|---|
| 当前 baseline prompt | 返回 27 个目标，几乎把所有出现的类群都当成 target | 最差，说明当前 prompt 的 target 定义太宽 |
| `formal_target_only` | 返回 4 个目标，包含正式 genus/species/subspecies heading，但漏掉 open-nomenclature 目标 | 明显优于 baseline，但对 open-nomenclature 处理不足 |
| `two_step_internal_labeling` | 只返回 2 个目标 | 过度收窄，把部分正式 target heading 也误判为非目标 |
| `scope_priority` | 输出混入句子、高阶分类单元、错误 scientific_name | 不适合直接使用 |

第一轮结论：

- prompt 必须明确区分 `formal target` 与 `incidental mention`；
- 只说“study target”不够；
- 需要明确 `formal heading` 和 `dedicated treatment` 两个准入条件；
- 需要显式排除 introduction、fossil list、figure caption、occurrence/comparison、prior literature 等 mention。

### 2.3 第二轮细化测试

在第一轮基础上继续测试了三种细化 prompt。

| Prompt 方案 | 结果 | 结论 |
|---|---|---|
| `formal_examples` | 返回 4 个目标，verbatim_name 接近正确，但漏掉 `Genus Eumorphotis Bittner, 1901` | 举例有帮助，但仍不够稳定 |
| `scope_examples` | 返回 4 个目标，仍漏掉一个 genus target | 不够稳定 |
| `heading_plus_treatment` | 返回 5 个目标，verbatim_name 全部正确 | 当前最佳 |

`heading_plus_treatment` 的核心规则是：

> A taxon is a target if it has a formal heading OR a dedicated treatment in the systematic-paleontology part.  
> Open-nomenclature taxa can be targets even without a binomial heading, as long as they have their own material/figures/description/comparison/occurrence section.

### 2.4 稳定性复测

用同一个 `heading_plus_treatment` prompt 复测两次。

两次都返回了 5 个正确的 `verbatim_name`：

```text
Genus Claraia Bittner, 1901
Claraia concentrica (Yabe, 1928)
Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966
Genus Eumorphotis Bittner, 1901
Eumorphotis sp. cf. E. multiformis Bittner
```

但 `scientific_name` 的质量不稳定。模型有时会把 author/year 或 `sp. cf.` 一起放进 `scientific_name`。

因此结论是：

- `verbatim_name` 可以交给 prompt 强约束；
- `scientific_name` 不能完全信任模型输出，应在本地做规范化或校验；
- 最终目标记录仍应以 `verbatim_name` 精确匹配 chunks 为准。

## 3. 最新推荐方案：功能性锚点 + 两阶段流程

### 3.1 为什么改用两阶段

单阶段 prompt 直接在全量 chunks 中找 target 时，容易把 introduction、fossil list、figure caption、occurrence/comparison、prior literature 里的普通 mention 也当成 target。

更稳的流程是：

1. 阶段一先让 GeoGPT 识别哪些 chunk 属于正式分类学处理区；
2. 阶段二只在这些 chunk 中提取 target taxa。

阶段一不需要依赖章节标题是否叫 `Systematic paleontology`，而是按文本功能判断。

### 3.2 阶段一：定位正式分类学处理区

阶段一的目标是把 chunk 分为：

- `formal_treatment`
- `not_formal_treatment`

判定规则：

```text
Classify a chunk as formal_treatment if it introduces a taxon with a formal heading,
or belongs to a dedicated treatment block such as Type species, Description, Remarks,
Material, Occurrence, Comparison, or Figures.
```

同时要求：

```text
Use the function of the text, not the exact section title.
The relevant part may be called "Systematic paleontology", "Systematics", "Taxonomy",
"Descriptions", or something else.
```

阶段一测试中，模型能正确把 chunk `19, 22, 41, 51, 53` 标记为正式处理区。

### 3.3 阶段二：只从正式处理区提取 target

阶段二不再从全量 chunks 中找 target，只在阶段一标记为 `formal_treatment` 的 chunks 中提取。

阶段二使用“宽候选 + 硬约束”的方式：

1. 返回 `genus`、`species`、`subspecies`、`variety`、`form`、`open_nomenclature` 级目标；
2. 不返回 `Order`、`Family`、`Superfamily` 等高阶分类单元；
3. `verbatim_name` 必须是最小连续 taxon-name span；
4. 不带相邻标题、图注、页码、图版号、同物异名或整句描述；
5. 保留 `Genus`、`sp.`、`cf.`、作者、年份和标点；
6. 用 few-shot 固定 genus 层格式。

### 3.4 阶段二 few-shot 示例

```text
1. If the text is:
   "Family Aviculopectinidae Meek and Hayden, 1964\nGenus Eumorphotis Bittner, 1901"
   return verbatim_name:
   "Genus Eumorphotis Bittner, 1901"

2. If the text is:
   "Eumorphotis sp. cf. E. multiformis Bittner\nFigures 3.11-3.13"
   return verbatim_name:
   "Eumorphotis sp. cf. E. multiformis Bittner"

3. If the text is:
   "Genus Claraia Bittner, 1901"
   return verbatim_name:
   "Genus Claraia Bittner, 1901"
```

## 4. 推荐 prompt 模板

### 4.1 阶段一 prompt

```text
You are locating the part of a research article that formally treats taxa.

TASK
Classify each chunk as either:
- "formal_treatment": a chunk that introduces a taxon with a formal heading, or belongs to a dedicated treatment block such as Type species, Description, Remarks, Material, Occurrence, Comparison, or Figures.
- "not_formal_treatment": a chunk that only mentions taxa in an introduction, fossil list, stratigraphy, occurrence note, comparison, figure caption, reference, or geological-age discussion.

IMPORTANT
- Use the function of the text, not the exact section title.
- The relevant part may be called "Systematic paleontology", "Systematics", "Taxonomy", "Descriptions", or something else.
- A standalone formal taxonomic heading is sufficient to mark formal_treatment.
- Do not mark a chunk formal_treatment merely because a taxon name appears there.

OUTPUT
Return exactly one JSON object and nothing else:
{"chunks":[{"chunk_seq":0,"classification":"formal_treatment|not_formal_treatment"}]}

CHUNKS
<serialized chunks>
```

### 4.2 阶段二 prompt

```text
The following chunks have already been identified as belonging to formal taxonomic treatment areas of the paper.

TASK
Return every distinct formal target taxon represented by these chunks.

ALLOWED TARGET LEVELS
Return only genus-, species-, subspecies-, variety-, form-, or open-nomenclature-level target taxa.
Do not return Order, Family, Superfamily, or other higher ranks.
Do not return a taxon merely because it appears in a section heading if that heading is only an Order or Family.

VERBATIM FORMAT RULES
- verbatim_name must be the smallest contiguous taxon-name span in the chunk text.
- Do not include adjacent headings, figure captions, page numbers, plate numbers, synonymy/history, or whole paragraphs.
- If a line contains "Genus X Author, year", copy exactly that whole line only.
- If an open-nomenclature taxon is followed by "Figures ...", copy only the taxon name and exclude the figure text.
- Keep "Genus", "sp.", "cf.", author/year, and punctuation exactly.
- scientific_name must be the normalized taxon name without author/year or the rank word "Genus".

FEW-SHOT
1. If the text is:
   "Family Aviculopectinidae Meek and Hayden, 1964\nGenus Eumorphotis Bittner, 1901"
   return verbatim_name:
   "Genus Eumorphotis Bittner, 1901"

2. If the text is:
   "Eumorphotis sp. cf. E. multiformis Bittner\nFigures 3.11-3.13"
   return verbatim_name:
   "Eumorphotis sp. cf. E. multiformis Bittner"

3. If the text is:
   "Genus Claraia Bittner, 1901"
   return verbatim_name:
   "Genus Claraia Bittner, 1901"

OUTPUT
Return exactly one JSON object and nothing else:
{"targets":[{"verbatim_name":"string","scientific_name":"string","taxon_level":"genus|species|subspecies|variety|form|open_nomenclature"}]}

CHUNKS
<serialized chunks>
```

## 5. 本地校验与后处理

### 5.1 `verbatim_name` 必须本地精确复验

模型返回 `verbatim_name` 后，本地必须在 chunks 中做精确匹配。

如果匹配失败，不允许模糊修正。应写入 warning：

```text
verbatim_name_not_found
```

### 5.2 `scientific_name` 不能直接信任

即使阶段二能稳定返回正确的 `verbatim_name`，`scientific_name` 仍可能不一致。

本地应做校验或规范化：

- `Genus Claraia Bittner, 1901` → `Claraia`
- `Claraia concentrica (Yabe, 1928)` → `Claraia concentrica`
- `Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966` → `Claraia intermedia multistriata`
- `Genus Eumorphotis Bittner, 1901` → `Eumorphotis`
- `Eumorphotis sp. cf. E. multiformis Bittner` → `Eumorphotis multiformis` 或作为 open-nomenclature 目标单独处理

如果模型输出的 `scientific_name` 无法安全规范化，应保留 `verbatim_name` 并写入 warning，不应用它做跨批合并键。

### 5.3 跨批合并

阶段二只处理阶段一筛出的正式处理 chunks，能显著减少普通 mention 污染。  
但跨批合并仍不能使用 first-wins。

建议：

1. 同一 normalized `scientific_name` 允许多个候选 `verbatim_name`；
2. 优先保留 formal heading 或 dedicated treatment 形式；
3. 无法判断时写入 warning，不强行合并。

## 6. 验证标准

最终结果必须满足：

1. 阶段二连续多次运行都能返回 5 个目标；
2. 每个 `verbatim_name` 都能在 chunks 中精确找到；
3. `Genus ... Bittner, 1901` 不能被简化成 `Claraia sp.` 或 `Eumorphotis sp.`；
4. open-nomenclature 目标必须保留完整 `Eumorphotis sp. cf. E. multiformis Bittner`；
5. 不应把 `Order` / `Family` 作为 target；
6. scope 数量应与真正的 formal target taxa 数量一致。

## 7. 最新结论

在本次复测中，阶段二连续 3 次都返回了正确的 5 个 `verbatim_name`：

```text
Genus Claraia Bittner, 1901
Claraia concentrica (Yabe, 1928)
Claraia intermedia multistriata Ichikawa in Ichikawa and Yin, 1966
Genus Eumorphotis Bittner, 1901
Eumorphotis sp. cf. E. multiformis Bittner
```

因此推荐方案更新为：

> 阶段一使用功能性锚点定位正式分类学处理区，阶段二只在这些 chunk 中提取 target taxa，并用 few-shot 和最小连续 taxon-name span 约束 `verbatim_name`。
