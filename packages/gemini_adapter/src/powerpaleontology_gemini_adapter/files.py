from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

from .config import GeminiConfig
from .exceptions import GeminiInputError, GeminiModelError


_BASE_URL = "https://generativelanguage.googleapis.com"
_FILES_UPLOAD_PATH = "/upload/v1beta/files"
_FILES_PATH = "/v1beta/files"
_GENERATE_CONTENT_PATH = "/v1beta/models/{model}:generateContent"
_DEFAULT_MIME_TYPE = "application/json"
_ACTIVE_FILE_STATES = {"ACTIVE"}
_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_MAX_UPLOAD_ATTEMPTS = 3
_RETRY_WAIT_SECONDS = 2.0
_FILE_ACTIVE_WAIT_SECONDS = 30.0


class _GeminiFilesHTTPStatusError(GeminiModelError):
    def __init__(self, status_code: int, body: str) -> None:
        self.status_code = status_code
        super().__init__(
            f"Gemini Files API returned status {status_code}: {body}"
        )


class GeminiFilesHTTPAdapter:
    """Upload a document to Gemini Files and use it in one generation call."""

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
        """Close the underlying HTTP connection."""

        self._http.close()

    def __enter__(self) -> "GeminiFilesHTTPAdapter":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def upload_json_file(
        self,
        path: Path,
        *,
        display_name: str | None = None,
    ) -> str:
        """Upload a local JSON file and return its Gemini file URI."""

        return self.upload_file(
            path,
            mime_type=_DEFAULT_MIME_TYPE,
            display_name=display_name,
        )

    def upload_file(
        self,
        path: Path,
        *,
        mime_type: str,
        display_name: str | None = None,
    ) -> str:
        """Upload a local file and wait until Gemini marks it active."""

        if not path.is_file():
            raise GeminiInputError(f"Gemini upload file does not exist: {path}")
        if not mime_type.strip():
            raise GeminiInputError("Gemini upload mime_type must not be empty")

        file_payload = self._upload_file(
            path=path,
            mime_type=mime_type,
            display_name=display_name or path.name,
        )
        file = file_payload.get("file")
        if not isinstance(file, dict):
            raise GeminiModelError(
                "Gemini Files API response does not contain a file object"
            )

        file_uri = file.get("uri")
        file_name = file.get("name")
        if not isinstance(file_uri, str) or not file_uri.strip():
            raise GeminiModelError(
                "Gemini Files API response has no file URI"
            )
        if isinstance(file_name, str) and file_name.strip():
            self._wait_until_active(file_name)
        return file_uri

    def complete_file(
        self,
        *,
        prompt: str,
        file_uri: str,
        mime_type: str = _DEFAULT_MIME_TYPE,
    ) -> dict[str, Any]:
        """Send one prompt plus an uploaded-file part and return JSON output."""

        if not prompt.strip():
            raise GeminiInputError("prompt must not be empty")
        if not file_uri.strip():
            raise GeminiInputError("Gemini file_uri must not be empty")

        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {
                            "file_data": {
                                "file_uri": file_uri,
                                "mime_type": mime_type,
                            },
                        },
                    ],
                },
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        response_payload = self._request_json(
            method="POST",
            path=_GENERATE_CONTENT_PATH.format(model=self.config.model),
            json_payload=payload,
        )
        return self._parse_output(response_payload)

    def _upload_file(
        self,
        *,
        path: Path,
        mime_type: str,
        display_name: str,
    ) -> dict[str, Any]:
        file_size = path.stat().st_size
        start_payload = {
            "file": {
                "display_name": display_name,
            },
        }
        start_headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-goog-api-key": self.config.api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(file_size),
            "X-Goog-Upload-Header-Content-Type": mime_type,
        }
        upload_url = self._request_upload_url(
            path=_FILES_UPLOAD_PATH,
            json_payload=start_payload,
            headers=start_headers,
        )

        last_error: GeminiModelError | None = None
        for attempt in range(_MAX_UPLOAD_ATTEMPTS):
            try:
                response = self._http.put(
                    upload_url,
                    content=path.read_bytes(),
                    headers={
                        "Content-Length": str(file_size),
                        "X-Goog-Upload-Command": "upload, finalize",
                        "X-Goog-Upload-Offset": "0",
                    },
                )
                return self._parse_json_response(response)
            except _GeminiFilesHTTPStatusError as error:
                if error.status_code not in _RETRYABLE_STATUS_CODES:
                    raise
                last_error = error
            except httpx.TransportError as error:
                last_error = GeminiModelError(
                    f"Failed to upload file to Gemini: {error}"
                )

            if attempt < _MAX_UPLOAD_ATTEMPTS - 1:
                time.sleep(_RETRY_WAIT_SECONDS)

        raise GeminiModelError(
            f"Gemini file upload failed after {_MAX_UPLOAD_ATTEMPTS} attempts: "
            f"{last_error}"
        )

    def _wait_until_active(self, file_name: str) -> None:
        deadline = time.monotonic() + _FILE_ACTIVE_WAIT_SECONDS
        while time.monotonic() < deadline:
            payload = self._request_json(
                method="GET",
                path=f"/v1beta/{file_name.lstrip('/')}",
            )
            file = payload.get("file", payload)
            if isinstance(file, dict) and file.get("state") in _ACTIVE_FILE_STATES:
                return
            time.sleep(0.5)
        raise GeminiModelError(
            "Gemini file did not become active before generation"
        )

    def _request_upload_url(
        self,
        *,
        path: str,
        json_payload: dict[str, Any],
        headers: dict[str, str],
    ) -> str:
        response = self._http.post(path, json=json_payload, headers=headers)
        if response.status_code >= 400:
            raise _GeminiFilesHTTPStatusError(
                response.status_code,
                response.text,
            )
        upload_url = response.headers.get("x-goog-upload-url")
        if not upload_url:
            raise GeminiModelError(
                "Gemini Files API response has no resumable upload URL"
            )
        return upload_url

    def _request_json(
        self,
        *,
        method: str,
        path: str,
        json_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_error: GeminiModelError | None = None
        for attempt in range(_MAX_UPLOAD_ATTEMPTS):
            try:
                response = self._http.request(
                    method,
                    path,
                    json=json_payload,
                    headers={"x-goog-api-key": self.config.api_key},
                )
                return self._parse_json_response(response)
            except _GeminiFilesHTTPStatusError as error:
                if error.status_code not in _RETRYABLE_STATUS_CODES:
                    raise
                last_error = error
            except httpx.TransportError as error:
                last_error = GeminiModelError(
                    f"Failed to call Gemini Files API: {error}"
                )

            if attempt < _MAX_UPLOAD_ATTEMPTS - 1:
                time.sleep(_RETRY_WAIT_SECONDS)

        raise GeminiModelError(
            f"Gemini Files API request failed after {_MAX_UPLOAD_ATTEMPTS} attempts: "
            f"{last_error}"
        )

    @staticmethod
    def _parse_json_response(response: httpx.Response) -> dict[str, Any]:
        if response.status_code >= 400:
            raise _GeminiFilesHTTPStatusError(
                response.status_code,
                response.text,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise GeminiModelError(
                "Gemini Files API returned invalid JSON"
            ) from error
        if not isinstance(payload, dict):
            raise GeminiModelError(
                "Gemini Files API response is not a JSON object"
            )
        return payload

    @staticmethod
    def _parse_output(payload: dict[str, Any]) -> dict[str, Any]:
        error = payload.get("error")
        if error is not None:
            raise GeminiModelError(f"Gemini API returned an error: {error}")

        output_text = GeminiFilesHTTPAdapter._extract_output_text(payload)
        output_text = output_text.strip()
        if output_text.startswith("```"):
            first_newline = output_text.find("\n")
            if first_newline >= 0:
                output_text = output_text[first_newline + 1 :]
            if output_text.endswith("```"):
                output_text = output_text[:-3]
            output_text = output_text.strip()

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
        candidates = payload.get("candidates")
        if isinstance(candidates, list):
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                content = candidate.get("content")
                if not isinstance(content, dict):
                    continue
                parts = content.get("parts")
                if not isinstance(parts, list):
                    continue
                text_parts = [
                    part["text"]
                    for part in parts
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                ]
                combined_text = "".join(text_parts)
                if combined_text.strip():
                    return combined_text

        raise GeminiModelError(
            "Gemini generateContent response has no output text"
        )

