#!/usr/bin/env bash
# Build, test and deploy the WLED presets in one go. Stops at the first failure.
#
#   ./pipeline.sh                       build, test, deploy to the saved device
#   ./pipeline.sh --no-deploy           build and test only (no device needed)
#   ./pipeline.sh --host 1.2.3.4        deploy to a different device
#   ./pipeline.sh --no-reboot           don't reboot after uploading the presets
set -euo pipefail
cd "$(dirname "$0")"

deploy=true
deploy_args=()
while [ $# -gt 0 ]; do
    case "$1" in
        --no-deploy) deploy=false ;;
        --host)
            [ $# -ge 2 ] || { echo "--host needs a value" >&2; exit 2; }
            deploy_args+=(--host "$2"); shift ;;
        --host=*|--no-reboot) deploy_args+=("$1") ;;
        -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

if ! command -v uv >/dev/null 2>&1; then
    echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

stage() { printf '\n==> %s\n' "$1"; }

# Build: generate the config and validate it. --host "" keeps this offline.
stage "Build: generate and validate presets"
uv run src/main.py --host ""

# Test: rehearse the whole pipeline against the fake WLED.
stage "Test: pytest against the fake WLED"
uv run pytest -v --durations=5

if ! $deploy; then
    stage "Skipping deploy (--no-deploy)"
    exit 0
fi

# Deploy: validate against the real device, rehearse, upload, verify, reboot.
stage "Deploy: upload to the device"
uv run src/main.py --upload "${deploy_args[@]+"${deploy_args[@]}"}"

stage "Pipeline done"
