#!/bin/sh
# A standalone gateway has no need for the Substrate adapter's xds-protos dependency.
set -eu
python=${1:?python interpreter}
source=${2:?absolute wheel path or exact X.Y.Z version}
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
case "$source" in
    /*.whl) requirement="$source[gateway,telemetry]" ;;
    [0-9]*.[0-9]*.[0-9]*) requirement="streamredact[gateway,telemetry]==$source" ;;
    *) echo "Expected a wheel path or version" >&2; exit 2 ;;
esac
"$python" -I -m venv "$stage/venv"
py="$stage/venv/bin/python"
cd "$stage"
PIP_CONFIG_FILE=/dev/null "$py" -I -m pip --isolated --require-virtualenv install \
    --no-cache-dir --only-binary=streamredact --index-url https://pypi.org/simple "$requirement"
"$py" -I -m pip check
"$py" -I "$root/integration/optional/test_operations.py" -v
