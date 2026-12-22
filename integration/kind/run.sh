#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
export KUBECONFIG="$tmp/config"
cluster="sr-${RANDOM}-$$"
k() { kubectl --kubeconfig "$KUBECONFIG" --context "kind-$cluster" "$@"; }
cleanup() {
    code=$?
    if (( code )); then
        k describe pod probe || true
        k logs probe -c gateway --tail=20 || true
        k logs probe -c nginx --tail=20 || true
    fi
    kind delete cluster --name "$cluster"
    rm -rf "$tmp"
}
maturin build --locked --release --strip --compatibility linux --manifest-path bindings/python/Cargo.toml -i python --out "$tmp"
docker build -t streamredact-test:local -f integration/kind/Dockerfile "$tmp"
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 120s
trap cleanup EXIT
kind load docker-image --name "$cluster" streamredact-test:local
k create configmap fixture --from-file=integration/kind/probe.py --from-file=integration/kind/nginx.conf
policy() {
    k create configmap rules --from-literal="policy.json=$1" --dry-run=client -o yaml | k apply -f -
}
probe() {
    k exec probe -c witness -- python /test/probe.py "$1" "${REQUESTS_PER_PHASE:-3000}"
}
policy '{"dlp_patterns":["old-secret"]}'
k apply -f integration/kind/pod.yaml
k wait --for=condition=Ready pod/probe --timeout=180s
probe initial
policy '{"invalid":true}'
k annotate pod probe rotation=invalid --overwrite
probe invalid
k logs probe -c gateway | grep -F 'Policy reload rejected'
policy '{"dlp_patterns":["new-secret"]}'
k annotate pod probe rotation=new --overwrite
probe new
k exec probe -c gateway -- python -c 'import os, signal; os.kill(1, signal.SIGTERM)'
for _ in {1..60}; do
    restarts=$(k get pod probe -o jsonpath='{.status.containerStatuses[?(@.name=="gateway")].restartCount}')
    if [[ "$restarts" == 1 ]]; then break; fi
    sleep 1
done
[[ "$restarts" == 1 ]]
k wait --for=condition=Ready pod/probe --timeout=90s
probe restart
