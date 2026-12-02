from __future__ import annotations

from typing import Any


def bbox_payload(bbox: Any | None) -> dict[str, float] | None:
    if bbox is None:
        return None
    return {
        "x0": bbox.x0,
        "x1": bbox.x1,
        "y0": bbox.y0,
        "y1": bbox.y1,
    }


def page_span_payload(span: Any) -> dict[str, Any]:
    return {
        "page_no": span.page_no,
        "bbox": bbox_payload(span.bbox),
    }


def block_payload(block: Any) -> dict[str, Any]:
    return {
        "block_id": block.block_id,
        "page_no": block.page_no,
        "block_type": block.block_type,
        "section": block.section,
        "text": block.text,
        "bbox": bbox_payload(block.bbox),
    }


def chunk_payload(chunk: Any, chunk_seq: int) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "document_id": chunk.document_id,
        "chunk_seq": chunk_seq,
        "page_no": chunk.page_no,
        "block_ids": list(chunk.block_ids),
        "section": chunk.section,
        "text": chunk.text,
        "bbox": bbox_payload(chunk.bbox),
        "page_spans": [
            page_span_payload(span) for span in chunk.page_spans
        ],
    }


def document_payload(document: Any) -> dict[str, Any]:
    return {
        "document_id": document.document_id,
        "source_path": document.source_path,
        "title": document.title,
        "page_count": len(document.pages),
        "block_count": len(document.blocks),
        "pages": [
            {
                "page_no": page.page_no,
                "width": page.width,
                "height": page.height,
            }
            for page in document.pages
        ],
        "blocks": [block_payload(block) for block in document.blocks],
    }
