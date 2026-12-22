"""Import-cheap registration for the Marker LightRAG parser."""

from __future__ import annotations

import os

from lightrag.parser.registry import ParserSpec, register_parser

_DEFAULT_LOCAL_ENDPOINT = "http://127.0.0.1:8001"
_DEFAULT_DATALAB_ENDPOINT = "https://www.datalab.to/api/v1/marker"
_VALID_API_MODES = ("datalab", "local")

_MARKER_SUFFIXES = frozenset(
    {
        "pdf",
        "docx",
        "pptx",
        "xlsx",
        "html",
        "htm",
        "epub",
        "png",
        "jpg",
        "jpeg",
        "webp",
        "tiff",
        "bmp",
    }
)


def _env_concurrency(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _marker_endpoint_configured() -> bool:
    mode = os.getenv("MARKER_API_MODE", "local").strip().lower()
    if mode == "local":
        endpoint = os.getenv("MARKER_ENDPOINT", _DEFAULT_LOCAL_ENDPOINT).strip()
        return bool(endpoint)
    if mode == "datalab":
        endpoint = os.getenv("MARKER_ENDPOINT", _DEFAULT_DATALAB_ENDPOINT).strip()
        api_key = os.getenv("MARKER_API_KEY", "").strip()
        return bool(endpoint and api_key)
    return False


def _marker_endpoint_requirement() -> str | None:
    mode = os.getenv("MARKER_API_MODE", "local").strip().lower()
    if mode == "local":
        if not os.getenv("MARKER_ENDPOINT", _DEFAULT_LOCAL_ENDPOINT).strip():
            return "MARKER_ENDPOINT"
        return None
    if mode == "datalab":
        if not os.getenv("MARKER_API_KEY", "").strip():
            return "MARKER_API_KEY"
        if not os.getenv("MARKER_ENDPOINT", _DEFAULT_DATALAB_ENDPOINT).strip():
            return "MARKER_ENDPOINT"
        return None
    allowed = ", ".join(_VALID_API_MODES)
    return f"valid MARKER_API_MODE ({allowed})"


def register() -> None:
    """Register the Marker parser without importing httpx or parser implementation."""
    register_parser(
        ParserSpec(
            engine_name="marker",
            impl="lightrag_marker_parser.parser:MarkerParser",
            suffixes=_MARKER_SUFFIXES,
            extra_suffixes_env="MARKER_ADDITIONAL_SUFFIXES",
            queue_group="marker",
            concurrency=_env_concurrency("MAX_PARALLEL_PARSE_MARKER", 2),
            endpoint_configured=_marker_endpoint_configured,
            endpoint_requirement=_marker_endpoint_requirement,
        )
    )
