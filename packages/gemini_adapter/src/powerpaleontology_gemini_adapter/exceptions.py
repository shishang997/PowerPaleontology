from __future__ import annotations


class GeminiError(Exception):
    """Gemini adapter 的基础异常。"""


class GeminiConfigError(GeminiError):
    """Gemini 配置缺失或无效。"""


class GeminiInputError(GeminiError):
    """发送给 Gemini 的输入无效。"""


class GeminiModelError(GeminiError):
    """Gemini 请求、响应或输出解析失败。"""
