#!/usr/bin/env bash
set -euo pipefail
umask 077

root="$(cd -- "$(dirname -- "$0")" && pwd -P)"
export AMO_WSL_ENV="${AMO_WSL_ENV:-$HOME/.local/share/amo-wsl}"
export AMO_HOME="${AMO_HOME:-$AMO_WSL_ENV/data}"
export AMO_PORT="${AMO_PORT:-18765}"
export PYTHONPATH="$root"
export PYTHONPYCACHEPREFIX="$AMO_WSL_ENV/pycache"
export PYTHONNOUSERSITE=1
export PYTEST_ADDOPTS="-o \"cache_dir=$AMO_WSL_ENV/pytest-cache\" ${PYTEST_ADDOPTS:-}"
python="$AMO_WSL_ENV/venv/bin/python"

if [[ $AMO_WSL_ENV != /* || $AMO_HOME != /* || ! $AMO_PORT =~ ^[1-9][0-9]{0,4}$ ]] || (( AMO_PORT > 65535 )); then
    echo "Use absolute Linux paths for AMO_WSL_ENV and AMO_HOME and a valid AMO_PORT." >&2
    exit 2
fi
case "${1:-help}" in
    install)
        shift
        exec bash "$root/scripts/wsl/install.sh" "$root" "$@"
        ;;
    autostart)
        shift
        exec python3 "$root/scripts/wsl/autostart.py" "$root" "$@"
        ;;
    help|-h|--help)
        echo "bash amo.sh install [--dev] [--semantic] [--experiments] [--offline]"
        echo "bash amo.sh start|serve|stop|restart|status|doctor|pair|open|revoke"
        echo "bash amo.sh autostart [show|enable|disable]"
        echo "Other AMO commands are forwarded to the Linux Python environment."
        exit 0
        ;;
esac
if [[ ! -x $python ]]; then
    echo "Install the Linux environment with bash amo.sh install first." >&2
    exit 1
fi
exec "$python" -m amo "$@"
