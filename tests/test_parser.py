"""Tests for MarkerParser (ExternalParserBase + IRDoc + sidecar)."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import httpx
from lightrag.parser.base import ParseContext
from lightrag.parser.external._common import raw_dir_for_parsed_dir

from lightrag_marker_parser.parser import MarkerParser


class _FakeRag:
    def __init__(self, working_dir: Path) -> None:
        self.working_dir = str(working_dir)
        self.persisted: list[tuple[str, dict]] = []

    def _resolve_source_file_for_parser(
        self,
        file_path: str,
        *,
        source_file: str | None = None,
        parser_engine: str | None = None,
    ) -> str:
        return source_file or file_path

    async def _persist_parsed_full_docs(self, doc_id: str, record: dict) -> None:
        self.persisted.append((doc_id, record))


def test_marker_parser_parse_cache_and_sidecar(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MARKER_API_MODE", "local")
    monkeypatch.setenv("MARKER_ENDPOINT", "http://127.0.0.1:8001")
    monkeypatch.delenv("MARKER_FORCE_REPARSE", raising=False)

    # Prevent archiving/deleting the temp source file
    import lightrag.pipeline as _pipeline

    async def _noop_archive(path: str) -> None:
        return None

    monkeypatch.setattr(_pipeline, "archive_docx_source_after_full_docs_sync", _noop_archive)

    source_pdf = tmp_path / "sample.pdf"
    source_pdf.write_bytes(b"%PDF-1.4\n%test\n")

    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    png_b64 = base64.b64encode(png_bytes).decode("ascii")

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "success": True,
                "output": "# Sample Document\n\nIntro paragraph.\n\n![Chart 1](fig1.png)\n",
                "images": {"fig1.png": png_b64},
                "metadata": {"pages": 1},
            },
        )

    rag = _FakeRag(tmp_path)
    ctx = ParseContext(
        rag=rag,
        doc_id="doc-1",
        file_path=str(source_pdf),
        content_data={
            "file_path": str(source_pdf),
            "source_file": str(source_pdf),
            "parse_engine": "marker",
        },
    )

    parser = MarkerParser(transport=httpx.MockTransport(handler))

    # 1. Cold parse
    res1 = asyncio.run(parser.parse(ctx))
    d1 = res1.to_dict()
    assert calls == 1
    assert d1["doc_id"] == "doc-1"
    assert d1["parse_engine"] == "marker"
    assert res1.parse_stage_skipped is False
    assert d1.get("parse_stage_skipped", False) is False
    assert "Sample Document" in d1["content"]
    assert len(rag.persisted) == 1

    rs = ctx.resolve("marker")
    raw_dir = raw_dir_for_parsed_dir(rs.parsed_dir, suffix=".marker_raw")
    decoded_img = raw_dir / "images" / "fig1.png"
    assert decoded_img.is_file()
    assert decoded_img.read_bytes() == png_bytes

    drawings_files = list(rs.parsed_dir.glob("*.drawings.json"))
    assert len(drawings_files) == 1
    drawings_data = json.loads(drawings_files[0].read_text(encoding="utf-8"))
    drawings = drawings_data["drawings"]
    assert len(drawings) == 1
    first_drawing = next(iter(drawings.values()))
    assert first_drawing["caption"] == "Chart 1"

    asset_files = list(rs.parsed_dir.glob("*.blocks.assets/*"))
    assert any(p.name == "fig1.png" and p.read_bytes() == png_bytes for p in asset_files)

    # 2. Warm parse -> raw_dir cache hit
    res2 = asyncio.run(parser.parse(ctx))
    assert calls == 1
    assert res2.parse_stage_skipped is True

    # 3. Force reparse -> cache bypassed
    monkeypatch.setenv("MARKER_FORCE_REPARSE", "true")
    res3 = asyncio.run(parser.parse(ctx))
    assert calls == 2
    assert res3.parse_stage_skipped is False

    # 4. Changed conversion option (options_signature) -> cache miss even with force_reparse off
    monkeypatch.delenv("MARKER_FORCE_REPARSE", raising=False)
    monkeypatch.setenv("MARKER_FORCE_OCR", "true")
    res4 = asyncio.run(parser.parse(ctx))
    assert calls == 3
    assert res4.parse_stage_skipped is False
