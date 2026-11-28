#!/bin/sh
set -e

REPO_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
if [ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
  PY="$REPO_ROOT/.venv/Scripts/python.exe"
elif [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  PY="$REPO_ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  PY="python"
fi

"$PY" "$REPO_ROOT/scripts/install_harness_hooks.py"
exec "$PY" "$REPO_ROOT/scripts/verify_harness.py" --mode session
