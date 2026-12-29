#!/usr/bin/env bash
# Starts the desktop application. The backend runs on its own: ./start_server.sh in another terminal.
here="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"
python="$here/.venv/bin/python"
if [ ! -x "$python" ]; then
    echo "The Python environment $here/.venv was not found. Create it with: python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt -r requirements-desktop.txt" >&2
    exit 2
fi
unset PYTHONPATH PYTHONHOME
cd -- "$here" || exit 2
address="$("$python" -B scripts/run_dev_server.py --desktop-address)" || exit $?
for name in $(compgen -e); do                 # the desktop needs no setting and no secret of the backend
    case "$name" in DASHBOARD_* | ODOO_*) unset "$name" ;; esac
done
exec "$python" -B -m desktop --backend-url "$address" "$@"
