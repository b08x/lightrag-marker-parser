# lightrag-marker-parser

Marker HTTP parser plugin for LightRAG, registered via the `lightrag.parsers` entry point (`marker = "lightrag_marker_parser.register:register"`).

Supports both:
- **Local `marker_server`** (`MARKER_API_MODE=local`, `POST {MARKER_ENDPOINT}/marker/upload`, default `http://127.0.0.1:8001` to avoid colliding with MinerU on `8000` or Docling on `5001`).
- **Datalab Cloud Marker API** (`MARKER_API_MODE=datalab`, async submit + `request_check_url` polling with `X-Api-Key`).

## Installation

Install in editable mode into LightRAG's Python environment:

```bash
uv pip install --python /home/b08x/.local/share/uv/tools/lightrag-hku/bin/python -e /home/b08x/LLMOS/lightrag-marker-parser
```

For development/testing (includes `pytest`):

```bash
uv pip install --python /home/b08x/.local/share/uv/tools/lightrag-hku/bin/python -e "/home/b08x/LLMOS/lightrag-marker-parser[dev]"
```

## Running Local `marker_server`

Start `marker_server` on `127.0.0.1:8001`:

```bash
./scripts/run-marker-server.sh
```

Override host/port with `MARKER_HOST` / `MARKER_PORT` if needed.

## Configuration

See [USAGE.md](USAGE.md) for the complete usage guide, per-file `engine_params` overrides, and all optional Marker settings.

| Variable | Default | Description |
| --- | --- | --- |
| `MARKER_API_MODE` | `local` | `local` or `datalab` |
| `MARKER_ENDPOINT` | `http://127.0.0.1:8001` (local) / `https://www.datalab.to/api/v1/marker` (datalab) | Marker API endpoint |
| `MARKER_API_KEY` | `""` | Required when `MARKER_API_MODE=datalab` |
| `MARKER_MODE` | `""` | Optional quality/speed mode (`auto`, `balanced`, `fast`, `indra`, `no_ocr`, `vllm`, `surya`, `accurate`) |
| `MARKER_OCR_BACKEND` | `""` | Optional OCR backend (`auto`, `surya`, `indra`) |
| `MARKER_FORCE_OCR` | `false` | Force OCR on all pages |
| `MARKER_DISABLE_OCR` | `false` | Disable OCR (local mode) |
| `MARKER_USE_LLM` | `false` | Enable Marker LLM-assisted parsing |
| `MARKER_STRIP_EXISTING_OCR` | `false` | Strip existing OCR text and re-OCR |
| `MARKER_KEEP_HEADERS_FOOTERS` | `false` | Preserve page headers and footers |
| `MARKER_PAGINATE_OUTPUT` | `false` | Include page delimiters in output |
| `MARKER_PAGE_RANGE` | `""` | Comma-separated page numbers/ranges (e.g. `0,5-10,20`) |
| `MARKER_OUTPUT_FORMAT` | `markdown` | `markdown`, `json`, `html`, or `chunks` |
| `MARKER_EXTRA_OPTIONS` | `""` | JSON object of extra form fields forwarded to the API |
| `MARKER_TIMEOUT` | `300` | Request / polling timeout in seconds |
| `MARKER_POLL_INTERVAL` | `2.0` | Datalab polling interval in seconds |
| `MAX_PARALLEL_PARSE_MARKER` | `2` | Worker concurrency for the `marker` queue group |
| `MARKER_ADDITIONAL_SUFFIXES` | `""` | Comma-separated extra file suffixes |
| `MARKER_FORCE_REPARSE` | `false` | Bypass `.marker_raw` cache |

Example `LIGHTRAG_PARSER` routing in `.env`:

```env
LIGHTRAG_PARSER=pdf:marker-iteC,*:native-iteC,*:legacy-C
```

## Testing

```bash
/home/b08x/.local/share/uv/tools/lightrag-hku/bin/python -m pytest -v tests/
```
