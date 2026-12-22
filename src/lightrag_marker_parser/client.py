"""Dual HTTP client for Marker (local marker_server and Datalab cloud API)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from lightrag.parser.external._common import env_bool, response_error_detail

DEFAULT_LOCAL_ENDPOINT = "http://127.0.0.1:8001"
DEFAULT_DATALAB_ENDPOINT = "https://www.datalab.to/api/v1/marker"
DEFAULT_TIMEOUT_SECONDS = 300.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_OUTPUT_FORMAT = "markdown"
VALID_API_MODES = frozenset({"local", "datalab"})
VALID_OUTPUT_FORMATS = frozenset({"markdown", "json", "html", "chunks"})


class MarkerClientError(RuntimeError):
    """Raised when a Marker HTTP request or conversion fails."""


class MarkerTimeoutError(TimeoutError, MarkerClientError):
    """Raised when a Marker conversion exceeds MARKER_TIMEOUT."""


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_float(value: Any, default: float) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _parse_extra_options(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, Mapping):
        return {str(k): v for k, v in value.items() if v is not None}
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MarkerClientError(
                f"Invalid MARKER_EXTRA_OPTIONS JSON: {exc}"
            ) from exc
        if not isinstance(parsed, dict):
            raise MarkerClientError(
                "MARKER_EXTRA_OPTIONS must decode to a JSON object."
            )
        return {str(k): v for k, v in parsed.items() if v is not None}
    raise MarkerClientError(
        "extra_options must be a mapping or JSON object string."
    )


def _format_form_value(value: Any) -> str:
    if isinstance(value, bool):
        return _bool_str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


@dataclass(frozen=True)
class MarkerClientConfig:
    """Resolved Marker client configuration and conversion options."""

    api_mode: str
    endpoint: str
    api_key: str = ""
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS
    mode: str | None = None
    ocr_backend: str | None = None
    force_ocr: bool = False
    disable_ocr: bool = False
    use_llm: bool = False
    keep_headers_footers: bool = False
    paginate_output: bool = False
    strip_existing_ocr: bool = False
    page_range: str | None = None
    output_format: str = DEFAULT_OUTPUT_FORMAT
    extra_options: tuple[tuple[str, Any], ...] = ()

    def endpoint_signature(self) -> str:
        return f"{self.api_mode}:{self.endpoint.rstrip('/')}"

    def extra_options_dict(self) -> dict[str, Any]:
        return dict(self.extra_options)

    def options_signature(self) -> str:
        payload = {
            "mode": self.mode or "",
            "ocr_backend": self.ocr_backend or "",
            "force_ocr": self.force_ocr,
            "disable_ocr": self.disable_ocr,
            "use_llm": self.use_llm,
            "keep_headers_footers": self.keep_headers_footers,
            "paginate_output": self.paginate_output,
            "strip_existing_ocr": self.strip_existing_ocr,
            "page_range": self.page_range or "",
            "output_format": self.output_format,
            "extra_options": self.extra_options_dict(),
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


@dataclass
class MarkerConversionResult:
    """Normalized conversion payload returned by local or Datalab Marker APIs."""

    output: str
    images: dict[str, str]
    metadata: dict[str, Any]
    task_id: str = ""


def load_marker_config(
    overrides: Mapping[str, Any] | None = None,
) -> MarkerClientConfig:
    """Load Marker configuration from environment variables and optional overrides."""
    opts = dict(overrides or {})

    api_mode = str(
        opts.get("api_mode") or os.getenv("MARKER_API_MODE", "local")
    ).strip().lower()
    if api_mode not in VALID_API_MODES:
        raise MarkerClientError(
            f"Unsupported MARKER_API_MODE={api_mode!r}; expected 'local' or 'datalab'."
        )

    default_endpoint = (
        DEFAULT_LOCAL_ENDPOINT if api_mode == "local" else DEFAULT_DATALAB_ENDPOINT
    )
    endpoint_raw = opts.get("endpoint")
    if endpoint_raw is None:
        endpoint_raw = os.getenv("MARKER_ENDPOINT", default_endpoint)
    endpoint = str(endpoint_raw).strip().rstrip("/")
    if not endpoint:
        raise MarkerClientError(
            f"MARKER_ENDPOINT must not be empty for MARKER_API_MODE={api_mode!r}."
        )

    api_key = str(
        opts.get("api_key")
        if opts.get("api_key") is not None
        else os.getenv("MARKER_API_KEY", "")
    ).strip()

    timeout = _parse_float(
        opts.get("timeout") if "timeout" in opts else os.getenv("MARKER_TIMEOUT"),
        DEFAULT_TIMEOUT_SECONDS,
    )
    poll_interval = _parse_float(
        opts.get("poll_interval")
        if "poll_interval" in opts
        else os.getenv("MARKER_POLL_INTERVAL"),
        DEFAULT_POLL_INTERVAL_SECONDS,
    )

    mode_raw = opts.get("mode") if "mode" in opts else os.getenv("MARKER_MODE", "")
    mode = str(mode_raw or "").strip() or None

    ocr_backend_raw = (
        opts.get("ocr_backend")
        if "ocr_backend" in opts
        else os.getenv("MARKER_OCR_BACKEND", "")
    )
    ocr_backend = str(ocr_backend_raw or "").strip() or None

    force_ocr = (
        _parse_bool(opts["force_ocr"])
        if "force_ocr" in opts
        else env_bool("MARKER_FORCE_OCR", False)
    )
    disable_ocr = (
        _parse_bool(opts["disable_ocr"])
        if "disable_ocr" in opts
        else env_bool("MARKER_DISABLE_OCR", False)
    )
    use_llm = (
        _parse_bool(opts["use_llm"])
        if "use_llm" in opts
        else env_bool("MARKER_USE_LLM", False)
    )
    keep_headers_footers = (
        _parse_bool(opts["keep_headers_footers"])
        if "keep_headers_footers" in opts
        else env_bool("MARKER_KEEP_HEADERS_FOOTERS", False)
    )
    paginate_output = (
        _parse_bool(opts["paginate_output"])
        if "paginate_output" in opts
        else env_bool("MARKER_PAGINATE_OUTPUT", False)
    )
    strip_existing_ocr = (
        _parse_bool(opts["strip_existing_ocr"])
        if "strip_existing_ocr" in opts
        else env_bool("MARKER_STRIP_EXISTING_OCR", False)
    )
    page_range_raw = (
        opts.get("page_range")
        if "page_range" in opts
        else os.getenv("MARKER_PAGE_RANGE", "")
    )
    page_range = str(page_range_raw or "").strip() or None

    output_format_raw = (
        opts.get("output_format")
        if "output_format" in opts
        else os.getenv("MARKER_OUTPUT_FORMAT", DEFAULT_OUTPUT_FORMAT)
    )
    output_format = str(output_format_raw or DEFAULT_OUTPUT_FORMAT).strip().lower()
    if output_format not in VALID_OUTPUT_FORMATS:
        raise MarkerClientError(
            f"Unsupported MARKER_OUTPUT_FORMAT={output_format!r}; "
            f"expected one of {sorted(VALID_OUTPUT_FORMATS)}."
        )

    extra_raw = (
        opts.get("extra_options")
        if "extra_options" in opts
        else os.getenv("MARKER_EXTRA_OPTIONS", "")
    )
    extra_dict = _parse_extra_options(extra_raw)
    extra_options = tuple(sorted(extra_dict.items()))

    return MarkerClientConfig(
        api_mode=api_mode,
        endpoint=endpoint,
        api_key=api_key,
        timeout=timeout,
        poll_interval=poll_interval,
        mode=mode,
        ocr_backend=ocr_backend,
        force_ocr=force_ocr,
        disable_ocr=disable_ocr,
        use_llm=use_llm,
        keep_headers_footers=keep_headers_footers,
        paginate_output=paginate_output,
        strip_existing_ocr=strip_existing_ocr,
        page_range=page_range,
        output_format=output_format,
        extra_options=extra_options,
    )


def _bool_str(value: bool) -> str:
    return "true" if value else "false"


def _guess_mime_type(filename: str) -> str:
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _raise_for_http_error(resp: httpx.Response, *, context: str) -> None:
    if resp.status_code < 400:
        return
    detail = response_error_detail(resp)
    raise MarkerClientError(
        f"Marker {context} failed with HTTP {resp.status_code} ({resp.request.url}): {detail}"
    )


class MarkerClient:
    """Async HTTP client supporting local marker_server and Datalab cloud API."""

    def __init__(
        self,
        config: MarkerClientConfig | None = None,
        *,
        overrides: Mapping[str, Any] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config or load_marker_config(overrides=overrides)
        self._transport = transport

    def _build_local_form_data(self) -> dict[str, str]:
        data: dict[str, str] = {
            "output_format": self.config.output_format,
            "force_ocr": _bool_str(self.config.force_ocr),
            "disable_ocr": _bool_str(self.config.disable_ocr),
            "use_llm": _bool_str(self.config.use_llm),
            "keep_headers_footers": _bool_str(self.config.keep_headers_footers),
            "paginate_output": _bool_str(self.config.paginate_output),
            "strip_existing_ocr": _bool_str(self.config.strip_existing_ocr),
        }
        if self.config.mode:
            data["mode"] = self.config.mode
        if self.config.ocr_backend:
            data["ocr_backend"] = self.config.ocr_backend
        if self.config.page_range:
            data["page_range"] = self.config.page_range
        for key, value in self.config.extra_options:
            if key != "file":
                data[key] = _format_form_value(value)
        return data

    def _build_datalab_form_data(self) -> dict[str, str]:
        data: dict[str, str] = {
            "output_format": self.config.output_format,
            "force_ocr": _bool_str(self.config.force_ocr),
            "use_llm": _bool_str(self.config.use_llm),
            "paginate": _bool_str(self.config.paginate_output),
            "strip_existing_ocr": _bool_str(self.config.strip_existing_ocr),
        }
        if self.config.mode:
            data["mode"] = self.config.mode
        if self.config.page_range:
            data["page_range"] = self.config.page_range
        for key, value in self.config.extra_options:
            if key != "file":
                data[key] = _format_form_value(value)
        return data

    async def convert_file(
        self,
        source_path: Path,
        *,
        upload_filename: str | None = None,
    ) -> MarkerConversionResult:
        if not source_path.is_file():
            raise FileNotFoundError(f"Marker source file not found: {source_path}")
        filename = upload_filename or source_path.name
        file_bytes = source_path.read_bytes()
        if self.config.api_mode == "local":
            return await self._convert_local(filename, file_bytes)
        return await self._convert_datalab(filename, file_bytes)

    async def _convert_local(
        self, filename: str, file_bytes: bytes
    ) -> MarkerConversionResult:
        url = f"{self.config.endpoint}/marker/upload"
        mime_type = _guess_mime_type(filename)
        files = {"file": (filename, file_bytes, mime_type)}
        data = self._build_local_form_data()

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.timeout),
                transport=self._transport,
            ) as client:
                resp = await client.post(url, files=files, data=data)
        except httpx.TimeoutException as exc:
            raise MarkerTimeoutError(
                f"Local marker_server request timed out after {self.config.timeout}s ({url})"
            ) from exc
        except httpx.HTTPError as exc:
            raise MarkerClientError(
                f"Local marker_server request failed ({url}): {exc}"
            ) from exc

        _raise_for_http_error(resp, context="local upload")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise MarkerClientError(
                f"Local marker_server returned invalid JSON ({url}): {resp.text[:500]}"
            ) from exc

        if not isinstance(payload, dict) or not payload.get("success", False):
            err = (
                payload.get("error")
                if isinstance(payload, dict)
                else "Unexpected response payload"
            )
            raise MarkerClientError(
                f"Local marker_server conversion failed: {err or 'Document conversion failed.'}"
            )

        images_raw = payload.get("images") or {}
        if not isinstance(images_raw, dict):
            images_raw = {}
        metadata_raw = payload.get("metadata") or {}
        if not isinstance(metadata_raw, dict):
            metadata_raw = {}

        return MarkerConversionResult(
            output=str(payload.get("output") or ""),
            images={str(k): str(v) for k, v in images_raw.items()},
            metadata=metadata_raw,
        )

    async def _convert_datalab(
        self, filename: str, file_bytes: bytes
    ) -> MarkerConversionResult:
        if not self.config.api_key:
            raise MarkerClientError(
                "MARKER_API_KEY is required when MARKER_API_MODE=datalab."
            )

        url = self.config.endpoint
        headers = {"X-Api-Key": self.config.api_key}
        mime_type = _guess_mime_type(filename)
        files = {"file": (filename, file_bytes, mime_type)}
        data = self._build_datalab_form_data()
        deadline = time.monotonic() + self.config.timeout

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.timeout),
                transport=self._transport,
            ) as client:
                submit_resp = await client.post(
                    url, headers=headers, files=files, data=data
                )
                _raise_for_http_error(submit_resp, context="Datalab submit")
                try:
                    submit_payload = submit_resp.json()
                except ValueError as exc:
                    raise MarkerClientError(
                        f"Datalab submit returned invalid JSON ({url}): {submit_resp.text[:500]}"
                    ) from exc

                if not isinstance(submit_payload, dict) or not submit_payload.get(
                    "success", False
                ):
                    err = (
                        submit_payload.get("error")
                        if isinstance(submit_payload, dict)
                        else "Unexpected submit payload"
                    )
                    raise MarkerClientError(
                        f"Datalab Marker submission failed: {err or 'Unknown error'}"
                    )

                check_url = str(submit_payload.get("request_check_url") or "").strip()
                if not check_url:
                    raise MarkerClientError(
                        "Datalab Marker response missing 'request_check_url'."
                    )
                task_id = str(submit_payload.get("request_id") or "")

                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise MarkerTimeoutError(
                            f"Datalab Marker job {task_id or check_url} timed out after {self.config.timeout}s"
                        )

                    poll_resp = await client.get(check_url, headers=headers)
                    _raise_for_http_error(poll_resp, context="Datalab poll")
                    try:
                        poll_payload = poll_resp.json()
                    except ValueError as exc:
                        raise MarkerClientError(
                            f"Datalab poll returned invalid JSON ({check_url}): {poll_resp.text[:500]}"
                        ) from exc

                    if not isinstance(poll_payload, dict):
                        raise MarkerClientError(
                            f"Datalab poll returned non-object JSON ({check_url})"
                        )

                    status = str(poll_payload.get("status") or "").strip().lower()
                    if status == "complete":
                        if not poll_payload.get("success", True):
                            err = poll_payload.get("error") or "Conversion failed"
                            raise MarkerClientError(
                                f"Datalab Marker conversion failed: {err}"
                            )
                        images_raw = poll_payload.get("images") or {}
                        if not isinstance(images_raw, dict):
                            images_raw = {}
                        metadata_raw = poll_payload.get("metadata") or {}
                        if not isinstance(metadata_raw, dict):
                            metadata_raw = {}
                        output = poll_payload.get("markdown")
                        if output is None:
                            output = poll_payload.get("output") or ""
                        return MarkerConversionResult(
                            output=str(output),
                            images={str(k): str(v) for k, v in images_raw.items()},
                            metadata=metadata_raw,
                            task_id=task_id,
                        )

                    if status in {"error", "failed"}:
                        err = poll_payload.get("error") or status
                        raise MarkerClientError(
                            f"Datalab Marker job {task_id} failed: {err}"
                        )

                    sleep_for = min(self.config.poll_interval, max(0.0, deadline - time.monotonic()))
                    if sleep_for <= 0:
                        raise MarkerTimeoutError(
                            f"Datalab Marker job {task_id or check_url} timed out after {self.config.timeout}s"
                        )
                    await asyncio.sleep(sleep_for)
        except httpx.TimeoutException as exc:
            raise MarkerTimeoutError(
                f"Datalab Marker HTTP request timed out after {self.config.timeout}s"
            ) from exc
        except MarkerClientError:
            raise
        except httpx.HTTPError as exc:
            raise MarkerClientError(f"Datalab Marker HTTP error: {exc}") from exc
