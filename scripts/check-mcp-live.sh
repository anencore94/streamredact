#!/bin/sh
# Run after package-go.sh native. Keep ContextForge and the 2025 SDK isolated.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
python=${STREAMREDACT_TEST_PYTHON:-python3.12}
"$python" -m venv "$stage/sdk"
"$python" -m venv "$stage/forge"
sdk="$stage/sdk/bin/python"
forge="$stage/forge/bin/python"
"$sdk" -I -m pip install 'mcp==1.30.0' 'uvicorn==0.58.0'
"$forge" -I -m pip install --config-settings=maturin.build-args=--locked \
    './bindings/python[contextforge]' 'mcp-contextforge-gateway==1.1.3' 'mcp==2.4.0'
(cd "$(cat dist/native/bundle-path)/go" && go build -tags streamredact_native -o "$stage/relay" ./cmd/streamredact-mcp)
"$sdk" -I examples/mcp/smoke.py "$stage/relay"
"$sdk" -I integration/optional/test_mcp_session.py "$stage/relay"
# Standalone FastMCP 3 uses the 1.x SDK. Keep it out of the CPEX environment.
"$sdk" -I -m pip install --config-settings=maturin.build-args=--locked './bindings/python[fastmcp]'
"$sdk" -I examples/mcp/fastmcp_demo.py
"$sdk" -I integration/optional/test_fastmcp.py
"$forge" -I integration/optional/test_mcp_client.py
(cd integration/optional/interceptorhost && go build -mod=readonly -o "$stage/interop" .)
"$forge" -I integration/optional/test_mcp_go.py "$stage/interop"
"$forge" -I integration/optional/test_contextforge.py
"$forge" -I integration/optional/test_contextforge_live.py
