#!/usr/bin/env bash
set -euo pipefail

HOST="${MARKER_HOST:-127.0.0.1}"
PORT="${MARKER_PORT:-8001}"
server="${MARKER_SERVER_BIN:-marker_server}"

if ! MARKER_SERVER_BIN="$(type -P -- "$server")" || [[ ! -f "$MARKER_SERVER_BIN" || ! -x "$MARKER_SERVER_BIN" ]]; then
  echo "error: cannot execute '$server'. Check PATH or set MARKER_SERVER_BIN to the executable." >&2
  exit 1
fi

# marker_server silently falls back to the interactive viewer (BaseHTTP/0.6,
# which lacks /marker/upload) if fastapi, uvicorn, or python-multipart are
# missing from its Python environment.
MARKER_PYTHON="$(head -n1 "$MARKER_SERVER_BIN" | sed 's/^#!//')"
if [[ -x "$MARKER_PYTHON" ]]; then
  if ! "$MARKER_PYTHON" -c "import fastapi, uvicorn, python_multipart" 2>/dev/null; then
    echo "error: marker_server's Python ($MARKER_PYTHON) is missing fastapi, uvicorn, or python-multipart." >&2
    echo "Fix with: uv pip install --python $MARKER_PYTHON fastapi uvicorn python-multipart" >&2
    exit 1
  fi
fi

exec "$MARKER_SERVER_BIN" --host "$HOST" --port "$PORT"
