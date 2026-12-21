#!/bin/sh
# Assemble only known build products and SDK sources. Never ship local policies.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
case "$1" in
    native) work=dist/native ;;
    wasm) work=dist/p2 ;;
    *) exit 2 ;;
esac
mkdir -p "$work"
out=$(mktemp -d "$root/dist/go-$1.XXXXXXXX")
rev=$(git rev-parse HEAD)
cp LICENSE bindings/python/licenses/RUST-STANDARD-LIBRARY-COPYRIGHT.html "$out/"
for guide in go-wasm go-native go-sdk; do
    sed "s|](\.\./|](https://github.com/anencore94/streamredact/blob/$rev/|g" "docs/$guide.md" > "$out/$guide.md"
done
cargo metadata --locked --offline --manifest-path bindings/wasm/Cargo.toml --format-version 1 > "$work/metadata.json"
node scripts/wasm-notices.mjs "$work/metadata.json" > "$out/THIRD-PARTY-NOTICES.txt"
# Use an allowlist so no local test, credential, cached module or config leaks.
for part in . bifrost kagent; do
    mkdir -p "$out/go/$part"
    cp "bindings/go/$part/go.mod" "bindings/go/$part/go.sum" "$out/go/$part/"
done
mkdir -p "$out/go/internal/inspect" "$out/go/internal/sdk" "$out/go/internal/sdktest" "$out/go/internal/loadtest"
for src in json_stream.go json_stream_cgo.go json_stream_cgo_test.go engine.go engine_test.go json.go json_test.go \
    internal/inspect/container.go internal/inspect/container_test.go \
    internal/inspect/json.go internal/inspect/json_borrow.go internal/inspect/json_compat.go internal/inspect/json_borrow_test.go internal/inspect/observe_test.go \
    internal/sdktest/suite.go internal/sdktest/suite_test.go internal/loadtest/load.go internal/loadtest/load_test.go \
    internal/sdk/view.go internal/sdk/view_test.go bifrost/mcp.go bifrost/mcp_result.go bifrost/mcp_test.go bifrost/fields.go bifrost/fields_test.go bifrost/responses.go bifrost/responses_test.go kagent/fields.go kagent/fields_test.go \
    profile_test.go native_disabled.go native_disabled_test.go \
    native_cgo.go native_cgo_test.go bifrost/plugin.go bifrost/plugin_test.go kagent/model.go kagent/model_test.go; do
    cp "bindings/go/$src" "$out/go/$src"
done
if [ "$1" = native ]; then
    mkdir -p "$out/go/lib" "$out/go/mcprelay" "$out/go/cmd/streamredact-mcp"
    cp bindings/go/mcprelay/relay.go bindings/go/mcprelay/relay_test.go bindings/go/mcprelay/session.go bindings/go/mcprelay/session_test.go "$out/go/mcprelay/"
    cp bindings/go/cmd/streamredact-mcp/main.go bindings/go/cmd/streamredact-mcp/main_test.go "$out/go/cmd/streamredact-mcp/"
    cp bindings/go/lib/libstreamredact_go.a "$out/go/lib/"
    cp bindings/go/native_stamp.go "$out/go/"
    printf '%s %s %s\n' "$rev" "$(go env GOOS)" "$(go env GOARCH)" > "$out/BUILD"
    (cd "$out" && shasum -a 256 BUILD go/lib/*.a go/cmd/streamredact-mcp/*.go go/internal/*/*.go go/*.go go/go.* go/*/*.go go/*/go.* > SHA256SUMS)
else
    cp "$STREAMREDACT_WASM" bindings/wasm/streamredact.mjs "$out/"
    (cd "$out" && shasum -a 256 streamredact_wasm.wasm streamredact.mjs go/internal/*/*.go go/*.go go/go.* go/*/*.go go/*/go.* > SHA256SUMS)
fi
./scripts/check-embedding-examples.sh "$out" "$1"
printf '%s\n' "$out" > "$work/bundle-path"
echo "Verified $1 bundle at $out"
