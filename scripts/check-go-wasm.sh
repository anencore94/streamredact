#!/bin/sh
# Run from a checkout. Never package or upload deployment policies.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
export STREAMREDACT_TEST_BACKEND=wasm GOWORK=off GOTOOLCHAIN=go1.27.4
export STREAMREDACT_WASM="$root/bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm"
export STREAMREDACT_ORACLE="$root/dist/p2/oracle.json"
mkdir -p dist/p2
manifest=bindings/wasm/Cargo.toml
cargo fmt --manifest-path "$manifest" -- --check
cargo clippy --manifest-path "$manifest" --locked --release --all-targets -- -D warnings
# Enable vectorized byte searches in the module consumed by both hosts.
# Keep home and checkout paths out of the downloadable module and offline page.
flags="-C target-feature=+simd128 --remap-path-prefix=$HOME=/build/home --remap-path-prefix=$root=/build/src --remap-path-prefix=/var/folders=/build/cache"
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="$flags" cargo rustc --manifest-path "$manifest" --locked --release --target wasm32-unknown-unknown -- -C link-arg=--max-memory=67108864
cargo run --manifest-path "$manifest" --locked --release --example oracle > "$STREAMREDACT_ORACLE"
node bindings/wasm/test.mjs
unformatted=$(gofmt -l bindings/go integration/optional/kagent_wasm.go)
if [ -n "$unformatted" ]; then
    echo "Run gofmt on $unformatted" >&2
    exit 1
fi
(cd bindings/go && go test -race -mod=readonly -count=1 -v -timeout 240s ./...)
(cd integration/grpc && go test -race -mod=readonly -count=1 -v -timeout 240s ./...)
(cd integration/collector && go test -race -mod=readonly -count=1 -v ./...)
for adapter in bifrost kagent; do
    (cd "bindings/go/$adapter" && CGO_ENABLED=0 go test -mod=readonly -count=1 -v -timeout 240s ./...)
done
./scripts/check-kagent-wasm.sh

./scripts/package-go.sh wasm
