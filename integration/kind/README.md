# Put NGINX in front of the gateway

Use [nginx.conf](nginx.conf) as the HTTP routing example. Only the Chat endpoint reaches
the standalone gateway, which authenticates and inspects a complete body before dispatch.
NGINX buffers uploads and passes responses through without buffering. Restrict direct access
to the provider and gateway. A missing gateway must never select an unguarded fallback.

[The test pod](pod.yaml) uses synthetic credentials, a loopback HTTP witness and no Service.
Do not deploy this fixture with customer data. Terminate TLS before accepting client tokens,
use HTTPS for remote providers and load credentials from a Secret in production. NGINX can
write unredacted request buffers to disk. Use appropriately sized memory-backed temporary
storage or enforce suitable disk controls. Mount the policy ConfigMap as a directory so
Kubernetes can project updates. Projection can lag behind the configured polling interval.

On a disposable Linux Docker host with Python 3.12, maturin, Rust, kubectl and kind, run
`integration/kind/run.sh`. It builds a local image, creates a new cluster with a separate
kubeconfig and deletes that cluster on exit. Use a dedicated Docker daemon for this test.
For a longer run set `REQUESTS_PER_PHASE=30000`. Each phase uses twelve concurrent clients
and alternates allowed and escaped blocked content after 1, 16 or 64 KiB of padding.
The witness verifies exact accepted call and byte counts plus upstream credentials.
The four phases check startup, invalid projection, replacement and process restart.
This measures a single Pod with simulated provider responses, excluding external networking,
TLS, multi-replica convergence and real model latency.
