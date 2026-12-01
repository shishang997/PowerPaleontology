from __future__ import annotations

import os
from dataclasses import dataclass

from .exceptions import GeminiConfigError


@dataclass(frozen=True)
class GeminiConfig:
    """Gemini 最终抽取配置。"""

    api_key: str
    model: str
    timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        if not self.api_key.strip():
            raise GeminiConfigError("api_key must not be empty")
        if not self.model.strip():
            raise GeminiConfigError("model must not be empty")
        if self.timeout_seconds <= 0:
            raise GeminiConfigError(
                "timeout_seconds must be greater than 0"
            )

    @classmethod
    def from_env(cls) -> "GeminiConfig":
        """从环境变量创建 Gemini 配置。"""

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        model = os.getenv("GEMINI_MODEL", "").strip()
        raw_timeout_seconds = os.getenv(
            "GEMINI_TIMEOUT_SECONDS",
            "120",
        )

        if not api_key:
            raise GeminiConfigError(
                "Missing GEMINI_API_KEY environment variable"
            )
        if not model:
            raise GeminiConfigError(
                "Missing GEMINI_MODEL environment variable"
            )

        try:
            timeout_seconds = float(raw_timeout_seconds)
        except ValueError as error:
            raise GeminiConfigError(
                "GEMINI_TIMEOUT_SECONDS must be a number"
            ) from error

        return cls(
            api_key=api_key,
            model=model,
            timeout_seconds=timeout_seconds,
        )
