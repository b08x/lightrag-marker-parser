"""Tests for MarkerClient local and Datalab HTTP adapters."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from lightrag_marker_parser.client import (
    MarkerClient,
    MarkerClientConfig,
    MarkerClientError,
    MarkerTimeoutError,
    load_marker_config,
)


def test_local_sync_upload_and_forwarded_flags(tmp_path: Path, monkeypatch) -> None:
    sample = tmp_path / "doc.pdf"
    sample.write_bytes(b"%PDF-1.4\n%fake\n")

    monkeypatch.setenv("MARKER_API_MODE", "local")
    monkeypatch.setenv("MARKER_ENDPOINT", "http://127.0.0.1:8001")
    monkeypatch.setenv("MARKER_MODE", "accurate")
    monkeypatch.setenv("MARKER_OCR_BACKEND", "surya")
    monkeypatch.setenv("MARKER_FORCE_OCR", "true")
    monkeypatch.setenv("MARKER_DISABLE_OCR", "false")
    monkeypatch.setenv("MARKER_USE_LLM", "true")
    monkeypatch.setenv("MARKER_KEEP_HEADERS_FOOTERS", "true")

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode("utf-8", errors="replace")
        return httpx.Response(
            200,
            json={
                "success": True,
                "output": "# Title\n\nHello world",
                "images": {"fig1.png": "AQID"},
                "metadata": {"pages": 1},
            },
        )

    client = MarkerClient(transport=httpx.MockTransport(handler))
    result = asyncio.run(client.convert_file(sample))

    assert captured["method"] == "POST"
    assert captured["url"] == "http://127.0.0.1:8001/marker/upload"
    body = str(captured["body"])
    assert 'name="mode"\r\n\r\naccurate' in body
    assert 'name="ocr_backend"\r\n\r\nsurya' in body
    assert 'name="force_ocr"\r\n\r\ntrue' in body
    assert 'name="disable_ocr"\r\n\r\nfalse' in body
    assert 'name="use_llm"\r\n\r\ntrue' in body
    assert 'name="keep_headers_footers"\r\n\r\ntrue' in body

    assert result.output == "# Title\n\nHello world"
    assert result.images == {"fig1.png": "AQID"}
    assert result.metadata == {"pages": 1}


def test_datalab_async_submit_and_poll(tmp_path: Path) -> None:
    sample = tmp_path / "report.pdf"
    sample.write_bytes(b"%PDF-1.4\n%fake\n")

    poll_count = 0
    seen_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        seen_headers.append(request.headers.get("X-Api-Key"))
        if request.method == "POST" and str(request.url) == "https://www.datalab.to/api/v1/marker":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "request_id": "req-123",
                    "request_check_url": "https://www.datalab.to/api/v1/marker/req-123",
                },
            )
        if request.method == "GET" and str(request.url) == "https://www.datalab.to/api/v1/marker/req-123":
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"status": "processing"})
            return httpx.Response(
                200,
                json={
                    "status": "complete",
                    "success": True,
                    "markdown": "# Datalab\n\nDone.",
                    "images": {"img_0.jpg": "BAUG"},
                    "metadata": {"page_count": 2},
                },
            )
        return httpx.Response(404, json={"error": "unexpected url"})

    cfg = MarkerClientConfig(
        api_mode="datalab",
        endpoint="https://www.datalab.to/api/v1/marker",
        api_key="dl_secret_key",
        timeout=10.0,
        poll_interval=0.01,
    )
    client = MarkerClient(config=cfg, transport=httpx.MockTransport(handler))
    result = asyncio.run(client.convert_file(sample))

    assert poll_count == 2
    assert seen_headers == ["dl_secret_key", "dl_secret_key", "dl_secret_key"]
    assert result.task_id == "req-123"
    assert result.output == "# Datalab\n\nDone."
    assert result.images == {"img_0.jpg": "BAUG"}
    assert result.metadata == {"page_count": 2}


def test_http_errors_and_success_false(tmp_path: Path) -> None:
    sample = tmp_path / "bad.pdf"
    sample.write_bytes(b"%PDF-1.4\n")

    # HTTP 500
    client_500 = MarkerClient(
        config=MarkerClientConfig(api_mode="local", endpoint="http://127.0.0.1:8001"),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(500, json={"detail": "boom"})
        ),
    )
    with pytest.raises(MarkerClientError, match="HTTP 500"):
        asyncio.run(client_500.convert_file(sample))

    # HTTP 200 with success=false
    client_fail = MarkerClient(
        config=MarkerClientConfig(api_mode="local", endpoint="http://127.0.0.1:8001"),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"success": False, "error": "bad pdf"})
        ),
    )
    with pytest.raises(MarkerClientError, match="bad pdf"):
        asyncio.run(client_fail.convert_file(sample))

    # Datalab missing API key
    client_no_key = MarkerClient(
        config=MarkerClientConfig(
            api_mode="datalab",
            endpoint="https://www.datalab.to/api/v1/marker",
            api_key="",
        )
    )
    with pytest.raises(MarkerClientError, match="MARKER_API_KEY"):
        asyncio.run(client_no_key.convert_file(sample))


def test_timeouts_raise_marker_timeout_error(tmp_path: Path) -> None:
    sample = tmp_path / "slow.pdf"
    sample.write_bytes(b"%PDF-1.4\n")

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client_local_timeout = MarkerClient(
        config=MarkerClientConfig(
            api_mode="local", endpoint="http://127.0.0.1:8001", timeout=1.0
        ),
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(MarkerTimeoutError, match="timed out"):
        asyncio.run(client_local_timeout.convert_file(sample))

    # Datalab polling timeout
    def never_done_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "request_id": "req-slow",
                    "request_check_url": "https://www.datalab.to/api/v1/marker/req-slow",
                },
            )
        return httpx.Response(200, json={"status": "processing"})

    client_poll_timeout = MarkerClient(
        config=MarkerClientConfig(
            api_mode="datalab",
            endpoint="https://www.datalab.to/api/v1/marker",
            api_key="dl_key",
            timeout=0.05,
            poll_interval=0.03,
        ),
        transport=httpx.MockTransport(never_done_handler),
    )
    with pytest.raises(MarkerTimeoutError, match="timed out"):
        asyncio.run(client_poll_timeout.convert_file(sample))


def test_load_marker_config_rejects_invalid_mode(monkeypatch) -> None:
    monkeypatch.setenv("MARKER_API_MODE", "invalid")
    with pytest.raises(MarkerClientError, match="Unsupported MARKER_API_MODE"):
        load_marker_config()


def test_optional_env_settings_and_extra_options(tmp_path: Path, monkeypatch) -> None:
    sample = tmp_path / "doc.pdf"
    sample.write_bytes(b"%PDF-1.4\n%fake\n")

    monkeypatch.setenv("MARKER_API_MODE", "local")
    monkeypatch.setenv("MARKER_PAGE_RANGE", "0,2-4")
    monkeypatch.setenv("MARKER_PAGINATE_OUTPUT", "true")
    monkeypatch.setenv("MARKER_STRIP_EXISTING_OCR", "true")
    monkeypatch.setenv("MARKER_OUTPUT_FORMAT", "markdown")
    monkeypatch.setenv(
        "MARKER_EXTRA_OPTIONS",
        '{"disable_image_extraction": true, "langs": ["en", "fr"]}',
    )

    captured_body = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = request.content.decode("utf-8", errors="replace")
        return httpx.Response(
            200,
            json={"success": True, "output": "# Page 0", "images": {}, "metadata": {}},
        )

    client = MarkerClient(transport=httpx.MockTransport(handler))
    asyncio.run(client.convert_file(sample))

    assert 'name="page_range"\r\n\r\n0,2-4' in captured_body
    assert 'name="paginate_output"\r\n\r\ntrue' in captured_body
    assert 'name="strip_existing_ocr"\r\n\r\ntrue' in captured_body
    assert 'name="output_format"\r\n\r\nmarkdown' in captured_body
    assert 'name="disable_image_extraction"\r\n\r\ntrue' in captured_body
    assert 'name="langs"\r\n\r\n["en","fr"]' in captured_body


def test_invalid_extra_options_or_output_format(monkeypatch) -> None:
    monkeypatch.setenv("MARKER_EXTRA_OPTIONS", "{not-json")
    with pytest.raises(MarkerClientError, match="Invalid MARKER_EXTRA_OPTIONS JSON"):
        load_marker_config()

    monkeypatch.delenv("MARKER_EXTRA_OPTIONS", raising=False)
    monkeypatch.setenv("MARKER_OUTPUT_FORMAT", "xml")
    with pytest.raises(MarkerClientError, match="Unsupported MARKER_OUTPUT_FORMAT"):
        load_marker_config()
