#!/bin/sh
# Start Loopwright, setting up its Python environment on first use.
# Arguments are passed on, e.g.  ./loopwright.sh --port 9000
set -e
cd "$(dirname "$0")"
if ! .venv/bin/python -c "import loopwright, numpy" >/dev/null 2>&1; then
    echo "Setting up Loopwright (first run only)..."
    if command -v uv >/dev/null 2>&1; then
        [ -d .venv ] || uv venv -q .venv
        uv pip install -q --python .venv/bin/python -e .
    else
        [ -d .venv ] || python3 -m venv .venv
        .venv/bin/python -m pip install -q -e .
    fi
fi
exec .venv/bin/python -m loopwright "$@"
