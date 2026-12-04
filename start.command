#!/bin/sh
# Double-click to open the World Index dashboard.
cd "$(dirname "$0")" || exit 1
if ! command -v uv >/dev/null 2>&1; then
    echo "uv is not installed. Install it with this command in Terminal, then try again:"
    echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
    read -r _
    exit 1
fi
exec uv run main.py
