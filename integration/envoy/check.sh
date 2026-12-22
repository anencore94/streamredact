#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
name="sr-processor-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$tmp"' EXIT
go test -mod=readonly -race -count=1 -tags streamredact_native ./...
go build -mod=readonly -tags streamredact_native -o "$tmp/processor" .
docker run --rm -d --name "$name" --network host -v "$PWD/envoy.yaml:/etc/envoy/envoy.yaml:ro" \
    envoyproxy/envoy:v1.36.4 -c /etc/envoy/envoy.yaml --concurrency 2
python3 -I test_live.py "$tmp/processor" -v || { docker logs "$name"; exit 1; }
