from __future__ import annotations


class StorageError(Exception):
    """Storage 模块的基础异常。"""


class StorageConfigError(StorageError):
    """存储配置无效。"""


class VectorStoreError(StorageError):
    """向量存储操作失败。"""


class VectorDimensionMismatchError(VectorStoreError):
    """向量维度与 collection 维度不一致。"""
