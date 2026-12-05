#!/usr/bin/env bash
# One-time dev setup: installs the pinned Python, all deps (incl. dev tools),
# the git pre-commit hooks, and asks for your WLED's IP. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
    echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

# Ask for the WLED device address (saved to .wled-host, git-ignored)
HOST_FILE=.wled-host
current="$(cat "$HOST_FILE" 2>/dev/null || true)"
while true; do
    read -r -p "WLED IP address${current:+ [$current]}: " host
    host="${host:-$current}"
    if [ -z "$host" ]; then
        echo "An IP address is required." >&2
        continue
    fi
    if curl -fsS --max-time 5 "http://$host/json/info" >/dev/null 2>&1; then
        echo "Found WLED at $host"
        break
    fi
    read -r -p "Couldn't reach WLED at $host. Use it anyway? [y/N] " yn
    case "$yn" in [yY]*) break ;; esac
done
echo "$host" > "$HOST_FILE"

uv python install "$(cat .python-version)"
uv sync
uv run pre-commit install -f

echo
echo "Setup done. Generate the presets with:  uv run src/main.py"
