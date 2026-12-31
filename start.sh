#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"

exec python3 "${DIR}/server.py" --host "${HOST}" --port "${PORT}" "$@"
