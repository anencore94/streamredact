#!/bin/sh
# Exercise the public wheel outside the checkout using synthetic traffic.
set -eu

version=${1:?provide the published streamredact version}
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
unset PYTHONPATH
"${STREAMREDACT_TEST_PYTHON:-python3.12}" -I -m venv "$stage/venv"
python="$stage/venv/bin/python"
cd "$stage"
PIP_CONFIG_FILE=/dev/null "$python" -I -m pip --isolated --require-virtualenv \
    --disable-pip-version-check install --quiet --no-cache-dir --only-binary=streamredact \
    --index-url https://pypi.org/simple --report pip-report.json \
    "streamredact[litellm,gateway,signed-approval]==$version" "litellm[proxy]==1.113.0"
"$root/scripts/check-installed-scenarios.sh" "$python" --pip-report "$stage/pip-report.json"
"$root/scripts/check-telemetry-wheel.sh" "$python" "$version"
