#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$1"
shift
cd "$root"
offline=()
extras=()
groups=(--no-dev)
for option in "$@"; do
    case "$option" in
        --offline) offline=(--offline) ;;
        --dev) groups=() ;;
        --semantic|--experiments) extras+=(--extra "${option#--}") ;;
        *) echo "Unknown install option: $option" >&2; exit 2 ;;
    esac
done
if [[ ! -f web/dist/index.html ]]; then
    echo "Missing web/dist. Build the dashboard in the source checkout first (see docs/wsl.md)." >&2
    exit 1
fi
runtime="$AMO_WSL_ENV"
mkdir -p "$runtime/downloads"
export UV_CACHE_DIR="$runtime/cache"
export UV_PYTHON_INSTALL_DIR="$runtime/python"
export UV_PYTHON_BIN_DIR="$runtime/bin"
export UV_PROJECT_ENVIRONMENT="$runtime/venv"
unset VIRTUAL_ENV
uv="$runtime/bin/uv"
if [[ ! -x $uv ]]; then
    if command -v uv >/dev/null; then
        uv="$(command -v uv)"
    else
        python3 "$root/scripts/wsl/bootstrap.py" "${offline[@]}"
    fi
fi
python="$runtime/venv/bin/python"
if [[ ! -x $python ]]; then
    if [[ -e $runtime/venv ]]; then
        echo "Incomplete Linux environment at $runtime/venv. Choose a separate AMO_WSL_ENV." >&2
        exit 1
    fi
    "$uv" python install "${offline[@]}" --no-bin 3.12
    "$uv" venv "${offline[@]}" --managed-python --python 3.12 "$runtime/venv"
fi
"$python" -c 'import sys; assert sys.version_info[:2] == (3,12) and sys.prefix != sys.base_prefix'
"$uv" export "${offline[@]}" --locked --no-emit-project "${groups[@]}" "${extras[@]}" \
    --output-file "$runtime/requirements.txt" >/dev/null
sources=()
if (( ${#offline[@]} )); then
    sources=(--offline --no-index --find-links "$runtime/downloads")
fi
"$uv" pip install --python "$python" --require-hashes "${sources[@]}" -r "$runtime/requirements.txt"
"$uv" pip check --python "$python"
"$python" -c 'from amo.api import create_app; import numpy, scipy, sklearn, pyarrow, uvicorn'
echo "Linux runtime installed in $runtime. Use bash amo.sh start and bash amo.sh pair."
