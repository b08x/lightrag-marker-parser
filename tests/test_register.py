"""Tests for lazy Marker parser registration."""

from __future__ import annotations

import importlib
import sys

from lightrag.parser import registry


def _reset_marker_registry(monkeypatch) -> None:
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))
    monkeypatch.setattr(registry, "_INSTANCE_CACHE", dict(registry._INSTANCE_CACHE))
    registry._REGISTRY.pop("marker", None)
    registry._INSTANCE_CACHE.pop("marker", None)


def test_register_is_lazy_and_does_not_import_httpx_or_parser(monkeypatch) -> None:
    _reset_marker_registry(monkeypatch)
    for mod_name in (
        "httpx",
        "lightrag_marker_parser.client",
        "lightrag_marker_parser.parser",
    ):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)

    mod = importlib.import_module("lightrag_marker_parser.register")
    mod.register()

    assert "marker" in registry._REGISTRY
    assert "httpx" not in sys.modules
    assert "lightrag_marker_parser.client" not in sys.modules
    assert "lightrag_marker_parser.parser" not in sys.modules

    spec = registry._REGISTRY["marker"]
    assert spec.engine_name == "marker"
    assert spec.impl == "lightrag_marker_parser.parser:MarkerParser"
    assert spec.queue_group == "marker"
    assert spec.extra_suffixes_env == "MARKER_ADDITIONAL_SUFFIXES"
    assert {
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
    }.issubset(spec.suffixes)


def test_register_concurrency_and_additional_suffixes(monkeypatch) -> None:
    _reset_marker_registry(monkeypatch)
    monkeypatch.setenv("MAX_PARALLEL_PARSE_MARKER", "5")
    monkeypatch.setenv("MARKER_ADDITIONAL_SUFFIXES", "rtf,odt")

    from lightrag_marker_parser.register import register

    register()
    spec = registry._REGISTRY["marker"]
    assert spec.concurrency == 5
    assert {"rtf", "odt"}.issubset(registry.available_engine_suffixes({"marker": spec}))


def test_endpoint_configured_and_requirement(monkeypatch) -> None:
    _reset_marker_registry(monkeypatch)
    from lightrag_marker_parser.register import register

    register()
    spec = registry._REGISTRY["marker"]

    # Local mode defaults to http://127.0.0.1:8001
    monkeypatch.delenv("MARKER_API_MODE", raising=False)
    monkeypatch.delenv("MARKER_ENDPOINT", raising=False)
    assert spec.endpoint_configured() is True
    assert spec.endpoint_requirement() is None

    # Empty endpoint in local mode
    monkeypatch.setenv("MARKER_ENDPOINT", "")
    assert spec.endpoint_configured() is False
    assert spec.endpoint_requirement() == "MARKER_ENDPOINT"

    # Datalab mode requires MARKER_API_KEY
    monkeypatch.setenv("MARKER_API_MODE", "datalab")
    monkeypatch.delenv("MARKER_ENDPOINT", raising=False)
    monkeypatch.delenv("MARKER_API_KEY", raising=False)
    assert spec.endpoint_configured() is False
    assert spec.endpoint_requirement() == "MARKER_API_KEY"

    monkeypatch.setenv("MARKER_API_KEY", "dl_test_key")
    assert spec.endpoint_configured() is True
    assert spec.endpoint_requirement() is None

    # Invalid mode
    monkeypatch.setenv("MARKER_API_MODE", "bogus")
    assert spec.endpoint_configured() is False
    req = spec.endpoint_requirement()
    assert req is not None and "MARKER_API_MODE" in req


def test_get_parser_resolves_marker_parser(monkeypatch) -> None:
    _reset_marker_registry(monkeypatch)
    from lightrag_marker_parser.parser import MarkerParser
    from lightrag_marker_parser.register import register

    register()
    parser = registry.get_parser("marker")
    assert isinstance(parser, MarkerParser)
