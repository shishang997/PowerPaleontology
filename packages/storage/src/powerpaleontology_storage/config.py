from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .exceptions import StorageConfigError


@dataclass(frozen=True)
class StorageConfig:
    """Chroma 向量存储配置。"""

    persist_directory: Path = Path("chroma_data")
    collection_name: str = "powerpaleontology_chunks"
    embedding_dimension: int = 384
    hnsw_space: str = "cosine"
    batch_size: int = 100

    def __post_init__(self) -> None:
        if not self.collection_name.strip():
            raise StorageConfigError("collection_name must not be empty")

        if any(character in self.collection_name for character in " \t\r\n"):
            raise StorageConfigError("collection_name must not contain whitespace")

        if self.embedding_dimension <= 0:
            raise StorageConfigError("embedding_dimension must be greater than 0")

        if self.hnsw_space not in {"cosine", "l2", "ip"}:
            raise StorageConfigError("hnsw_space must be cosine, l2, or ip")

        if self.batch_size <= 0:
            raise StorageConfigError("batch_size must be greater than 0")

    @classmethod
    def from_env(cls) -> "StorageConfig":
        persist_directory = Path(os.getenv("CHROMA_PERSIST_DIR", "chroma_data"))
        collection_name = os.getenv(
            "CHROMA_COLLECTION_NAME", "powerpaleontology_chunks"
        )

        try:
            embedding_dimension = int(
                os.getenv("CHROMA_EMBEDDING_DIMENSION", "384")
            )
        except ValueError as error:
            raise StorageConfigError(
                "CHROMA_EMBEDDING_DIMENSION must be an integer"
            ) from error

        try:
            batch_size = int(os.getenv("CHROMA_BATCH_SIZE", "100"))
        except ValueError as error:
            raise StorageConfigError(
                "CHROMA_BATCH_SIZE must be an integer"
            ) from error

        return cls(
            persist_directory=persist_directory,
            collection_name=collection_name,
            embedding_dimension=embedding_dimension,
            hnsw_space=os.getenv("CHROMA_HNSW_SPACE", "cosine"),
            batch_size=batch_size,
        )
