#!/bin/sh
# Test an explicit native build. Only the cross-backend test needs WASM.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
export GOWORK=off GOTOOLCHAIN=go1.27.4 CGO_ENABLED=1 STREAMREDACT_TEST_BACKEND=native
mkdir -p dist/native
manifest=bindings/wasm/Cargo.toml
./scripts/build-go-native.sh
cargo fmt --manifest-path "$manifest" -- --check
cargo clippy --manifest-path "$manifest" --locked --profile native --features native --all-targets -- -D warnings
cargo test --manifest-path "$manifest" --locked --profile native --features native --lib
export STREAMREDACT_ORACLE="$root/dist/native/oracle.json"
cargo run --manifest-path "$manifest" --locked --release --example oracle > "$STREAMREDACT_ORACLE"
CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS="-C target-feature=+simd128" cargo rustc \
    --manifest-path "$manifest" --locked --release --target wasm32-unknown-unknown \
    -- -C link-arg=--max-memory=67108864
export STREAMREDACT_WASM="$root/bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm"
(cd bindings/go && go test -race -tags streamredact_native -mod=readonly -count=1 -v -timeout 240s ./...)
(cd integration/grpc && go test -race -tags streamredact_native -mod=readonly -count=1 -v -timeout 240s ./...)
unset STREAMREDACT_WASM
# Exercise the compatibility decoder used on older Go toolchains.
(cd bindings/go && GOEXPERIMENT=nojsonv2 go test -tags streamredact_native -mod=readonly -count=1 -run '^(TestJSON|FuzzInspectJSON)' .)
(cd bindings/go && GOEXPERIMENT=cgocheck2 go test -tags streamredact_native -mod=readonly -count=1 -run '^Test(NativeSingleField|MaskText|BorrowedNativeString|JSONToolResults|NativeOwnershipAndShutdown|EveryCut|StagingOwnsReadsAndFlushesFinalByte)$' . ./internal/sdk)
(cd bindings/go && CGO_ENABLED=0 go test -tags streamredact_native -mod=readonly -run '^TestNativeRequiresExplicitBuild$' .)
for adapter in bifrost kagent; do
    (cd "bindings/go/$adapter" && go test -tags streamredact_native -mod=readonly -count=1 -v -timeout 240s ./...)
done
./scripts/check-kagent-wasm.sh
./scripts/package-go.sh native
