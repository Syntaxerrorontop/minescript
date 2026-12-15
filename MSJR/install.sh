#!/usr/bin/env sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PYTHON_BIN=""

for candidate in python3.15 python3.14 python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    printf '\nMSJR — MineScript Java Runtime\n' >&2
    printf 'Made by Syntax Studios — Designing the future.\n' >&2
    printf 'Website: https://syntax-studios.org\n' >&2
    printf '========================================================\n' >&2
    printf '[FAIL] Python 3.11 or newer is required (Python 3.15 recommended).\n' >&2
    printf 'Install Python from https://www.python.org/downloads/ or your OS package manager,\n' >&2
    printf 'then re-run "%s/install.sh".\n' "$SCRIPT_DIR" >&2
    exit 1
fi

exec "$PYTHON_BIN" "$SCRIPT_DIR/installer/msjr_installer.py" "$@"
