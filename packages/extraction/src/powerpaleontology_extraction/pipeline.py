from __future__ import annotations

from typing import Protocol, runtime_checkable

from powerpaleontology_retrieval import Retriever

from .context import build_evidence_contexts
from .evidence_selector import EvidenceUnit
from .parser import parse_taxon_extraction
from .prompt import build_strict_taxon_extraction_prompt
from .schema import ExtractionRequest, TaxonExtraction


@runtime_checkable
class PromptCompleter(Protocol):
    """严格抽取流水线使用的模型补全接口。"""

    def complete(self, prompt: str) -> str:
        """发送 prompt，并返回模型原始输出。"""

        ...


def run_taxon_extraction(
    request: ExtractionRequest,
    *,
    retriever: Retriever,
    adapter: PromptCompleter,
) -> TaxonExtraction:
    """执行检索、构造严格 prompt、调用模型并解析校验结果。"""

    contexts = build_evidence_contexts(request, retriever=retriever)
    units = [
        EvidenceUnit(
            unit_id=f"unit-{context.chunk_id}",
            document_id=context.document_id,
            chunk_id=context.chunk_id,
            block_ids=context.block_ids,
            paragraph_id=f"unit-{context.chunk_id}-paragraph-0001",
            page_no=context.page_no,
            section=context.section,
            sentence_id=f"unit-{context.chunk_id}",
            text=context.text,
            char_start=0,
            char_end=len(context.text),
            role="direct",
        )
        for context in contexts
    ]
    prompt = build_strict_taxon_extraction_prompt(request, units=units)
    raw_response = adapter.complete(prompt)
    return parse_taxon_extraction(
        raw_response,
        allowed_chunk_ids={context.chunk_id for context in contexts},
        evidence_units=units,
        target_taxon=request.target_taxon,
    )


def build_taxon_extraction_prompt(
    target_taxon: str,
    document_id: str,
    *,
    evidence_units: list[EvidenceUnit],
) -> str:
    """构造可缓存 prompt；checkpoint 使用它的稳定哈希。"""

    request = ExtractionRequest(
        target_taxon=target_taxon,
        document_id=document_id,
    )
    return build_strict_taxon_extraction_prompt(
        request,
        units=evidence_units,
    )


def run_taxon_extraction_from_units(
    target_taxon: str,
    document_id: str,
    *,
    evidence_units: list[EvidenceUnit],
    adapter: PromptCompleter,
) -> TaxonExtraction:
    """使用 per-taxon evidence pack 执行严格抽取。"""

    prompt = build_taxon_extraction_prompt(
        target_taxon,
        document_id,
        evidence_units=evidence_units,
    )
    raw_response = adapter.complete(prompt)
    return parse_taxon_extraction(
        raw_response,
        evidence_units=evidence_units,
        target_taxon=target_taxon,
    )
