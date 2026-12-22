# Go client interceptors

See the [gRPC guide](../../docs/grpc.md) for installation, registration and scope.
From the checkout root choose either backend for the loopback tests.

```sh
rustup target add wasm32-unknown-unknown
cargo build --locked --manifest-path bindings/wasm/Cargo.toml --target wasm32-unknown-unknown --release
(cd integration/grpc && go test -mod=readonly -count=1 -v ./...)
```

For native Rust on supported systems with cgo enabled, run

```sh
rustup component add llvm-tools-preview
scripts/build-go-native.sh
(cd integration/grpc && STREAMREDACT_TEST_BACKEND=native go test -tags streamredact_native -mod=readonly -race -count=1 -v ./...)
```
