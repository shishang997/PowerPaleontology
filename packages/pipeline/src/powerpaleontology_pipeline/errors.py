from __future__ import annotations


class PipelineError(Exception):
    """一个 pipeline 阶段的包装异常。"""

    def __init__(self, stage: str, error: Exception) -> None:
        self.stage = stage
        self.error = error
        super().__init__(f"{stage} failed: {error}")
