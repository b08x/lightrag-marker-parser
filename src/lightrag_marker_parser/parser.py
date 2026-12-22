"""Marker engine adapter implementing LightRAG's ExternalParserBase."""

from __future__ import annotations

import base64
import binascii
import itertools
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from lightrag.parser.external._base import ExternalParserBase
from lightrag.parser.external._common import compute_size_and_hash
from lightrag.parser.external._manifest import (
    MANIFEST_FILENAME,
    Manifest,
    ManifestFile,
    load_manifest,
    write_manifest,
)
from lightrag.sidecar.ir import AssetSpec, IRBlock, IRDoc, IRDrawing, IRPosition
from lightrag.sidecar.placeholders import PLACEHOLDER_TOKEN_RE

from lightrag_marker_parser.client import MarkerClient, load_marker_config

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_DATA_URI_PREFIX_RE = re.compile(r"^data:[^;]+;base64,", re.IGNORECASE)


def _decode_base64_image(raw_b64: str) -> bytes:
    cleaned = _DATA_URI_PREFIX_RE.sub("", raw_b64.strip())
    return base64.b64decode(cleaned, validate=False)


def _safe_image_filename(key: str, used_names: set[str]) -> str:
    base = Path(key).name.strip() or "image"
    # Replace characters that could cause issues on filesystems or XML attrs
    base = re.sub(r"[^A-Za-z0-9._\-]", "_", base)
    if not Path(base).suffix:
        base = f"{base}.jpg"
    stem = Path(base).stem
    suffix = Path(base).suffix.lower()
    candidate = f"{stem}{suffix}"
    idx = 1
    while candidate in used_names:
        candidate = f"{stem}_{idx}{suffix}"
        idx += 1
    used_names.add(candidate)
    return candidate


def _select_markdown_file(raw_dir: Path, manifest: Manifest | None) -> Path:
    if manifest is not None:
        md_rel = (manifest.extras or {}).get("markdown_file") or manifest.critical_file.path
        if md_rel:
            candidate = raw_dir / md_rel
            if candidate.is_file():
                return candidate
    candidates = sorted(p for p in raw_dir.glob("*.md") if p.is_file())
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise RuntimeError(f"Marker raw bundle at {raw_dir} contains no .md file")
    return candidates[0]


def _split_markdown_sections(markdown_text: str) -> list[dict[str, Any]]:
    """Split markdown into heading-scoped sections, ignoring fenced code blocks."""
    sections: list[dict[str, Any]] = []
    heading_stack: list[tuple[int, str]] = []
    current_heading = ""
    current_level = 0
    current_parents: list[str] = []
    current_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    def _flush() -> None:
        body = "\n".join(current_lines).strip("\n")
        if current_heading or body.strip():
            sections.append(
                {
                    "heading": current_heading,
                    "level": current_level,
                    "parent_headings": list(current_parents),
                    "body": body,
                }
            )

    for line in markdown_text.splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = token[0]
                fence_len = len(token)
            elif token[0] == fence_char and len(token) >= fence_len:
                in_fence = False
            current_lines.append(line)
            continue

        if not in_fence:
            heading_match = _ATX_HEADING_RE.match(line)
            if heading_match:
                _flush()
                current_lines = []
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                current_parents = [h for _, h in heading_stack]
                heading_stack.append((level, title))
                current_heading = title
                current_level = level
                current_lines.append(line)
                continue

        current_lines.append(line)

    _flush()
    return sections


class MarkerParser(ExternalParserBase):
    """LightRAG external parser delegating to local marker_server or Datalab API."""

    engine_name = "marker"
    raw_dir_suffix = ".marker_raw"
    force_reparse_env = "MARKER_FORCE_REPARSE"

    def __init__(self, *, transport: Any = None) -> None:
        self._transport = transport

    def is_bundle_valid(
        self,
        raw_dir: Path,
        source_path: Path,
        *,
        engine_params: Mapping[str, Any] | None = None,
    ) -> bool:
        manifest = load_manifest(raw_dir, expected_engine=self.engine_name)
        if manifest is None:
            return False

        try:
            config = load_marker_config(overrides=engine_params)
        except Exception:
            return False

        if manifest.api_mode != config.api_mode:
            return False
        if manifest.endpoint_signature != config.endpoint_signature():
            return False
        if manifest.options_signature != config.options_signature():
            return False

        try:
            src_size, src_hash = compute_size_and_hash(source_path)
        except OSError:
            return False

        if (
            manifest.source_size_bytes != src_size
            or manifest.source_content_hash != src_hash
        ):
            return False

        crit = manifest.critical_file
        if not crit.path:
            return False
        crit_path = raw_dir / crit.path
        if not crit_path.is_file():
            return False
        crit_size, crit_hash = compute_size_and_hash(crit_path)
        if crit_size != crit.size or (crit.sha256 and crit_hash != crit.sha256):
            return False

        for entry in manifest.files:
            file_path = raw_dir / entry.path
            if not file_path.is_file():
                return False
            if file_path.stat().st_size != entry.size:
                return False

        return True

    async def download_into(
        self,
        raw_dir: Path,
        source_path: Path,
        *,
        upload_name: str,
        engine_params: Mapping[str, Any] | None = None,
    ) -> None:
        client = MarkerClient(overrides=engine_params, transport=self._transport)
        result = await client.convert_file(source_path, upload_filename=upload_name)

        stem = Path(upload_name).stem or source_path.stem or "document"
        md_path = raw_dir / f"{stem}.md"
        md_path.write_text(result.output, encoding="utf-8")

        meta_path = raw_dir / f"{stem}.meta.json"
        meta_path.write_text(
            json.dumps(result.metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        images_dir = raw_dir / "images"
        used_names: set[str] = set()
        image_map: dict[str, str] = {}
        manifest_files: list[ManifestFile] = []

        if result.images:
            images_dir.mkdir(parents=True, exist_ok=True)
            for key, b64_payload in result.images.items():
                if not b64_payload:
                    continue
                try:
                    img_bytes = _decode_base64_image(b64_payload)
                except (binascii.Error, ValueError) as exc:
                    raise RuntimeError(
                        f"Marker returned invalid base64 for image {key!r}: {exc}"
                    ) from exc
                safe_name = _safe_image_filename(key, used_names)
                img_path = images_dir / safe_name
                img_path.write_bytes(img_bytes)
                rel_path = f"images/{safe_name}"
                image_map[key] = rel_path
                manifest_files.append(
                    ManifestFile(path=rel_path, size=len(img_bytes), sha256=None)
                )

        md_size, md_hash = compute_size_and_hash(md_path)
        meta_size = meta_path.stat().st_size
        critical = ManifestFile(path=md_path.name, size=md_size, sha256=md_hash)
        all_files = [
            critical,
            ManifestFile(path=meta_path.name, size=meta_size, sha256=None),
            *manifest_files,
        ]
        src_size, src_hash = compute_size_and_hash(source_path)

        manifest = Manifest(
            engine=self.engine_name,
            api_mode=client.config.api_mode,
            endpoint_signature=client.config.endpoint_signature(),
            options_signature=client.config.options_signature(),
            source_content_hash=src_hash,
            source_size_bytes=src_size,
            source_filename_at_parse=upload_name,
            task_id=result.task_id,
            downloaded_at=datetime.now(timezone.utc).isoformat(),
            critical_file=critical,
            files=all_files,
            total_size_bytes=sum(f.size for f in all_files),
            extras={
                "markdown_file": md_path.name,
                "metadata_file": meta_path.name,
                "images": image_map,
            },
        )
        write_manifest(raw_dir, manifest)

    def build_ir(self, raw_dir: Path, document_name: str) -> IRDoc:
        manifest = load_manifest(raw_dir, expected_engine=self.engine_name)
        md_path = _select_markdown_file(raw_dir, manifest)
        markdown_text = md_path.read_text(encoding="utf-8")

        raw_image_map: dict[str, str] = {}
        if manifest is not None and isinstance(manifest.extras, dict):
            raw_image_map = dict(manifest.extras.get("images") or {})

        # Fallback discovery if manifest had no image map but images/ exists
        if not raw_image_map and (raw_dir / "images").is_dir():
            for p in sorted((raw_dir / "images").iterdir()):
                if p.is_file():
                    raw_image_map[p.name] = f"images/{p.name}"

        # Build lookup table matching original key, basename, or unquoted target
        lookup_by_ref: dict[str, tuple[str, Path]] = {}
        for orig_key, rel_path in raw_image_map.items():
            img_path = raw_dir / rel_path
            if not img_path.is_file():
                continue
            lookup_by_ref[orig_key] = (orig_key, img_path)
            lookup_by_ref.setdefault(Path(orig_key).name, (orig_key, img_path))
            lookup_by_ref.setdefault(img_path.name, (orig_key, img_path))

        reserved_keys = {
            m.group(2) for m in PLACEHOLDER_TOKEN_RE.finditer(markdown_text)
        }
        counter = itertools.count(1)

        def _next_img_key() -> str:
            while True:
                key = f"img{next(counter)}"
                if key not in reserved_keys:
                    return key

        assets: list[AssetSpec] = []
        seen_asset_refs: set[str] = set()
        referenced_keys: set[str] = set()

        def _register_asset(orig_key: str, img_path: Path) -> str:
            asset_ref = f"marker:{img_path.name}"
            if asset_ref not in seen_asset_refs:
                seen_asset_refs.add(asset_ref)
                assets.append(
                    AssetSpec(
                        ref=asset_ref,
                        suggested_name=img_path.name,
                        source=img_path,
                    )
                )
            referenced_keys.add(orig_key)
            return asset_ref

        sections = _split_markdown_sections(markdown_text)
        blocks: list[IRBlock] = []
        doc_title = ""

        for sec in sections:
            heading = sec["heading"]
            level = sec["level"]
            parent_headings = sec["parent_headings"]
            body = sec["body"]

            if not doc_title and level == 1 and heading:
                doc_title = heading

            drawings: list[IRDrawing] = []

            def _replace_image(match: re.Match[str]) -> str:
                alt_text = match.group(1).strip()
                target = match.group(2).strip().strip("<>")
                resolved = (
                    lookup_by_ref.get(target)
                    or lookup_by_ref.get(unquote(target))
                    or lookup_by_ref.get(Path(unquote(target)).name)
                )
                if resolved is None:
                    return match.group(0)
                orig_key, img_path = resolved
                asset_ref = _register_asset(orig_key, img_path)
                placeholder = _next_img_key()
                fmt = img_path.suffix.lstrip(".").lower() or "jpeg"
                drawings.append(
                    IRDrawing(
                        placeholder_key=placeholder,
                        asset_ref=asset_ref,
                        fmt=fmt,
                        caption=alt_text,
                        src=target,
                    )
                )
                return f"{{{{IMG:{placeholder}}}}}"

            content_template = _MD_IMAGE_RE.sub(_replace_image, body)
            positions = (
                [IRPosition(type="heading", anchor=heading)] if heading else []
            )
            blocks.append(
                IRBlock(
                    content_template=content_template,
                    heading=heading,
                    level=level,
                    parent_headings=parent_headings,
                    positions=positions,
                    drawings=drawings,
                )
            )

        # Ensure any decoded images not explicitly linked in Markdown are still
        # emitted as drawings so VLM analysis can inspect them.
        unreferenced = [
            (orig_key, raw_dir / rel_path)
            for orig_key, rel_path in raw_image_map.items()
            if orig_key not in referenced_keys and (raw_dir / rel_path).is_file()
        ]
        if unreferenced:
            extra_drawings: list[IRDrawing] = []
            extra_tokens: list[str] = []
            for orig_key, img_path in unreferenced:
                asset_ref = _register_asset(orig_key, img_path)
                placeholder = _next_img_key()
                fmt = img_path.suffix.lstrip(".").lower() or "jpeg"
                extra_drawings.append(
                    IRDrawing(
                        placeholder_key=placeholder,
                        asset_ref=asset_ref,
                        fmt=fmt,
                        caption="",
                        src=orig_key,
                    )
                )
                extra_tokens.append(f"{{{{IMG:{placeholder}}}}}")
            if blocks:
                last = blocks[-1]
                prefix = f"{last.content_template}\n\n" if last.content_template else ""
                last.content_template = prefix + "\n".join(extra_tokens)
                last.drawings.extend(extra_drawings)
            else:
                blocks.append(
                    IRBlock(
                        content_template="\n".join(extra_tokens),
                        drawings=extra_drawings,
                    )
                )

        if not doc_title:
            doc_title = Path(document_name).stem

        doc_format = Path(document_name).suffix.lstrip(".").lower() or "pdf"
        return IRDoc(
            document_name=document_name,
            document_format=doc_format,
            doc_title=doc_title,
            split_option={"split_type": "heading"},
            blocks=blocks,
            assets=assets,
        )

    def validate_ir(self, ir: IRDoc, *, file_path: str, raw_dir: Path) -> None:
        if not ir.blocks:
            raise ValueError(
                f"Marker IR builder produced zero blocks for {file_path} "
                f"(raw_dir={raw_dir})"
            )
