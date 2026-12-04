#!/bin/sh
# Double-click to open the World Index dashboard.
cd "$(dirname "$0")" || exit 1
# uv's installer puts it here. A Terminal opened before the install doesn't
# have it on PATH yet, so look there too.
PATH="$HOME/.local/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    echo "World Index needs uv, which sets up Python and the dashboard's libraries."
    echo "It is not installed on this computer. It can be installed now from astral.sh:"
    echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo
    printf "Install uv now? [y/N] "
    read -r answer
    case "$answer" in
        [yY]*) ;;
        *)
            echo "Install it later with the command above, then open this file again."
            read -r _
            exit 1
            ;;
    esac
    if ! curl -LsSf https://astral.sh/uv/install.sh | sh; then
        echo "The installation did not finish. Run the command above in Terminal, then try again."
        read -r _
        exit 1
    fi
    if ! command -v uv >/dev/null 2>&1; then
        echo "uv is installed but this window can't find it. Close it and open this file again."
        read -r _
        exit 1
    fi
    echo
    echo "uv is installed. The first start takes a minute while it sets up Python."
fi
exec uv run main.py
