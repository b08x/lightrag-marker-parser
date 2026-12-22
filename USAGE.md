# Using `lightrag-marker-parser`

`lightrag-marker-parser` is a LightRAG parser plugin (`engine_name="marker"`) that delegates document extraction over HTTP to either a local `marker_server` (`POST /marker/upload`) or the Datalab cloud Marker API. It caches raw outputs in `<document>.marker_raw/`, decodes returned base64 images into LightRAG sidecar artifacts (`*.drawings.json` + `*.blocks.assets/`) for VLM (`i`) analysis, and feeds heading-scoped Markdown into LightRAG's chunkers (including `parent_child` / `C`).

---

## 1. Quick Start (Local `marker_server`)

### Step 1: Start `marker_server`

> **Prerequisite:** `marker_server` requires `fastapi`, `uvicorn`, and `python-multipart` in its Python environment; otherwise it silently falls back to the interactive viewer (`BaseHTTP`) which returns `404 not found` on `/marker/upload`. Activate Marker’s Python environment before installing missing dependencies:
> ```bash
> uv pip install fastapi uvicorn python-multipart
> ```

From the repository root, launch `marker_server` on port `8001` (avoiding MinerU on `8000` and Docling on `5001`):

```bash
./scripts/run-marker-server.sh
```

The launcher finds `marker_server` on `PATH`. Set `MARKER_SERVER_BIN` to use a specific executable.

To bind a different host or port:

```bash
MARKER_HOST=0.0.0.0 MARKER_PORT=8002 ./scripts/run-marker-server.sh
```

### Step 2: Configure `.env`

Edit `.env` in the directory where you run LightRAG.

```env
# Route PDFs to Marker with VLM image analysis (i), table/equation markers (te),
# and custom parent_child chunker (C).
LIGHTRAG_PARSER=pdf:marker-iteC,*:native-iteC,*:legacy-C

MARKER_API_MODE=local
MARKER_ENDPOINT=http://127.0.0.1:8001
MARKER_MODE=balanced
MARKER_OCR_BACKEND=auto
MARKER_FORCE_OCR=false
MARKER_DISABLE_OCR=false
MARKER_USE_LLM=false
MARKER_STRIP_EXISTING_OCR=false
MARKER_KEEP_HEADERS_FOOTERS=false
MARKER_PAGINATE_OUTPUT=false
MARKER_TIMEOUT=300
MAX_PARALLEL_PARSE_MARKER=2
```

### Step 3: Start LightRAG

Start `lightrag-server` normally from the directory containing `.env`:

```bash
lightrag-server
```

LightRAG discovers `marker` automatically via the `lightrag.parsers` entry point.

---

## 2. Using Datalab Cloud Marker API

To use Datalab's hosted `/api/v1/marker` endpoint instead of a local `marker_server`:

```env
MARKER_API_MODE=datalab
MARKER_ENDPOINT=https://www.datalab.to/api/v1/marker
MARKER_API_KEY=your_datalab_api_key
MARKER_TIMEOUT=300
MARKER_POLL_INTERVAL=2.0
```

In `datalab` mode, `MarkerClient` submits the file with `X-Api-Key`, polls `request_check_url` every `MARKER_POLL_INTERVAL` seconds until `status == "complete"`, and enforces `MARKER_TIMEOUT` across the full job.

---

## 3. Supported File Types & Routing

Default suffixes registered for `marker`:

- **Documents**: `pdf`, `docx`, `pptx`, `xlsx`
- **Web / E-books**: `html`, `htm`, `epub`
- **Raster Images**: `png`, `jpg`, `jpeg`, `webp`, `tiff`, `bmp`

To add more suffixes (e.g. `tif`), set:

```env
MARKER_ADDITIONAL_SUFFIXES=tif
```

To route multiple formats to Marker in `LIGHTRAG_PARSER`, list them before the fallback:

```env
LIGHTRAG_PARSER=pdf:marker-iteC,docx:marker-iteC,pptx:marker-iteC,*:native-iteC,*:legacy-C
```

---

## 4. All Configuration & Optional Marker Settings

### Connection & Concurrency

| Environment Variable | Default | Description |
| --- | --- | --- |
| `MARKER_API_MODE` | `local` | Backend adapter: `local` (`marker_server`) or `datalab` (Datalab cloud). |
| `MARKER_ENDPOINT` | `http://127.0.0.1:8001` (`local`) / `https://www.datalab.to/api/v1/marker` (`datalab`) | Base URL for `local` (`/marker/upload` is appended) or full submit URL for `datalab`. |
| `MARKER_API_KEY` | `""` | API key sent in `X-Api-Key` header (required when `MARKER_API_MODE=datalab`). |
| `MARKER_TIMEOUT` | `300` | Request / polling timeout in seconds. |
| `MARKER_POLL_INTERVAL` | `2.0` | Polling interval in seconds (`datalab` mode). |
| `MAX_PARALLEL_PARSE_MARKER` | `2` | Worker concurrency for the `marker` queue group. |
| `MARKER_ADDITIONAL_SUFFIXES` | `""` | Comma-separated extra file extensions to advertise for `marker`. |
| `MARKER_FORCE_REPARSE` | `false` | Bypass `.marker_raw/` cache and re-run Marker on every parse. |

### Marker Conversion Options

All `marker_server` `/marker/upload` parameters and common Datalab options can be configured via environment variables or per-file `engine_params`:

| Environment Variable | `engine_params` key | Default | Valid Values / Notes |
| --- | --- | --- | --- |
| `MARKER_MODE` | `mode` | `""` (server default) | `auto`, `balanced`, `fast`, `indra`, `no_ocr`, `vllm`, `surya`, `accurate` |
| `MARKER_OCR_BACKEND` | `ocr_backend` | `""` (server default) | `auto`, `surya`, `indra` (`local` mode) |
| `MARKER_FORCE_OCR` | `force_ocr` | `false` | `true` / `false` — force OCR on all pages |
| `MARKER_DISABLE_OCR` | `disable_ocr` | `false` | `true` / `false` — pure text-layer extraction, never call OCR (`local` mode) |
| `MARKER_USE_LLM` | `use_llm` | `false` | `true` / `false` — enable LLM-assisted hybrid parsing |
| `MARKER_STRIP_EXISTING_OCR` | `strip_existing_ocr` | `false` | `true` / `false` — strip embedded OCR text and re-OCR |
| `MARKER_KEEP_HEADERS_FOOTERS` | `keep_headers_footers` | `false` | `true` / `false` — keep running page headers and footers (`local` mode) |
| `MARKER_PAGINATE_OUTPUT` | `paginate_output` | `false` | `true` / `false` — include page delimiters (sent as `paginate_output` locally, `paginate` for Datalab) |
| `MARKER_PAGE_RANGE` | `page_range` | `""` | Comma-separated 0-indexed pages/ranges, e.g. `0,5-10,20` |
| `MARKER_OUTPUT_FORMAT` | `output_format` | `markdown` | `markdown`, `json`, `html`, `chunks` (keep `markdown` for LightRAG IR/chunking) |
| `MARKER_EXTRA_OPTIONS` | `extra_options` | `""` | JSON object string of additional form fields forwarded to the Marker API (e.g. `'{"disable_image_extraction": true, "langs": ["en"]}'`) |

> **Cache Behavior:** All conversion options are hashed into `options_signature()` inside `.marker_raw/manifest.json`. Changing any option automatically invalidates the cached bundle for subsequent parses of that file.

---

## 5. Per-File Overrides (`engine_params`)

When invoking LightRAG's parser with encoded engine parameters (e.g. `marker[force_ocr=true,page_range=0-3]`), `MarkerParser` merges `engine_params` over environment defaults before computing `options_signature()` and calling `MarkerClient`.

---

## 6. Verification & Troubleshooting

Activate LightRAG’s Python environment and return to the plugin repository root.

- **Run unit tests**:
  ```bash
  python -m pytest -v ./tests/
  ```
- **Check plugin discovery**:
  ```bash
  python -c "from lightrag.parser.plugins import load_third_party_parsers; print(load_third_party_parsers())"
  ```
- **Check `marker_server` health**: Open `http://127.0.0.1:8001/docs` or `http://127.0.0.1:8001/info` while `run-marker-server.sh` is running.
