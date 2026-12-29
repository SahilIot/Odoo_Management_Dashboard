#!/usr/bin/env bash
# Starts the dashboard backend. Its settings come from the .env file next to this script. Stop it with Ctrl+C.
here="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"
python="$here/.venv/bin/python"
if [ ! -x "$python" ]; then
    echo "The Python environment $here/.venv was not found. Create it with: python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt -r requirements-desktop.txt" >&2
    exit 2
fi
unset PYTHONPATH PYTHONHOME
cd -- "$here" && exec "$python" -B scripts/run_dev_server.py "$@"
