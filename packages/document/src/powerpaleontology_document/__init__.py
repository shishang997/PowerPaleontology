"""Document parsing, body region selection, and chunk construction."""

from .chunking import build_chunks
from .ingestion import parse_document
from .models import MarkdownRegion
from .region import select_body_region

__all__ = [
    "MarkdownRegion",
    "build_chunks",
    "parse_document",
    "select_body_region",
]
