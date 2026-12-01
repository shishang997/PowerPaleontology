from __future__ import annotations

import json
import time
from typing import Any

import httpx

from .config import GeminiConfig
from .exceptions import GeminiInputError, GeminiModelError


_BASE_URL = "https://generativelanguage.googleapis.com"
_INTERACTIONS_PATH = "/v1beta/interactions"
_API_REVISION = "2026-05-20"
_RETRYABLE_STATUS_CODES = {500, 502, 503, 504}
_MAX_REQUEST_ATTEMPTS = 2
_RETRY_WAIT_SECONDS = 2.0


class _GeminiHTTPStatusError(GeminiModelError):
    def __init__(self, status_code: int, body: str) -> None:
        self.status_code = status_code
        super().__init__(
            f"Gemini API returned status {status_code}: {body}"
        )


class GeminiHTTPAdapter:
    """调用 Google Gemini REST API 并返回完整 JSON object。"""

    def __init__(
        self,
        config: GeminiConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self._http = httpx.Client(
            base_url=_BASE_URL,
            timeout=config.timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        """关闭底层 HTTP 连接。"""

        self._http.close()

    def __enter__(self) -> "GeminiHTTPAdapter":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def complete(self, prompt: str) -> dict[str, Any]:
        """发送完整 prompt，返回 Gemini 输出的 JSON object。"""

        if not prompt.strip():
            raise GeminiInputError("prompt must not be empty")

        last_error: GeminiModelError | None = None
        for attempt in range(_MAX_REQUEST_ATTEMPTS):
            try:
                payload = self._request_json(prompt)
                return self._parse_output(payload)
            except _GeminiHTTPStatusError as error:
                if error.status_code not in _RETRYABLE_STATUS_CODES:
                    raise
                last_error = error
            except httpx.TransportError as error:
                last_error = GeminiModelError(
                    f"Failed to call Gemini API: {error}"
                )

            if attempt < _MAX_REQUEST_ATTEMPTS - 1:
                time.sleep(_RETRY_WAIT_SECONDS)

        raise GeminiModelError(
            f"Gemini request failed after {_MAX_REQUEST_ATTEMPTS} attempts: "
            f"{last_error}"
        ) from last_error

    def _request_json(self, prompt: str) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Api-Revision": _API_REVISION,
            "x-goog-api-key": self.config.api_key,
        }
        payload = {
            "model": self.config.model,
            "input": prompt,
        }
        response = self._http.post(
            _INTERACTIONS_PATH,
            json=payload,
            headers=headers,
        )

        if response.status_code >= 400:
            raise _GeminiHTTPStatusError(
                response.status_code,
                response.text,
            )

        try:
            result = response.json()
        except ValueError as error:
            raise GeminiModelError(
                "Gemini API returned invalid JSON"
            ) from error

        if not isinstance(result, dict):
            raise GeminiModelError(
                "Gemini API JSON response is not an object"
            )
        return result

    @staticmethod
    def _parse_output(payload: dict[str, Any]) -> dict[str, Any]:
        error = payload.get("error")
        if error is not None:
            raise GeminiModelError(
                f"Gemini API returned an error: {error}"
            )

        output_text = GeminiHTTPAdapter._extract_output_text(payload)
        try:
            parsed_output = json.loads(output_text)
        except (TypeError, json.JSONDecodeError) as error:
            raise GeminiModelError(
                "Gemini response is not valid JSON"
            ) from error

        if not isinstance(parsed_output, dict):
            raise GeminiModelError(
                "Gemini response JSON is not an object"
            )
        return parsed_output

    @staticmethod
    def _extract_output_text(payload: dict[str, Any]) -> str:
        output_text = payload.get("output_text")
        if isinstance(output_text, str) and output_text.strip():
            return output_text

        steps = payload.get("steps")
        if isinstance(steps, list):
            for step in reversed(steps):
                if not isinstance(step, dict):
                    continue
                if step.get("type") != "model_output":
                    continue

                content = step.get("content")
                if isinstance(content, str) and content.strip():
                    return content
                if not isinstance(content, list):
                    continue

                text_parts = [
                    part["text"]
                    for part in content
                    if isinstance(part, dict)
                    and isinstance(part.get("text"), str)
                ]
                combined_text = "".join(text_parts)
                if combined_text.strip():
                    return combined_text

        raise GeminiModelError(
            "Gemini API response has no model output text"
        )
