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
The five phases check startup, invalid projection, replacement, process restart
and client plus provider token rotation via a Secret and Pod recreation.
A peer Pod must be able to open the NGINX port and must fail to open both
loopback backends via the Pod IP. This checks listener placement only.
The test does not install NetworkPolicy or isolate other containers in the Pod.
Client wall-time percentiles include JSON construction, local HTTP and response
consumption. Linux VmHWM is the high-water RSS of the current gateway process
since startup. VmRSS is a snapshot after the phase.
This measures a single Pod with simulated provider responses, excluding external networking,
TLS, multi-replica convergence and real model latency.

## Reproduction record

[Linux CI run 50959398702](https://github.com/anencore94/streamredact/actions/runs/50959398702)
used revision `79c62dad7f98`, the default `integration/kind/run.sh` settings,
12 clients and 3,000 requests per phase. The peer reached NGINX only.
In each phase the witness received 1,500 requests, exactly 41,590,500 allowed
body bytes and zero credential errors. The other 1,500 requests were denied
with zero additional provider body bytes. The time measurements exclude
configuration propagation, restarts and the separate routing and auth probes.

| Phase | Requests/s | p95 ms | p99 ms | Gateway VmHWM KiB |
| --- | ---: | ---: | ---: | ---: |
| Initial | 1032.4 | 16.85 | 24.68 | 44372 |
| Invalid policy | 1020.3 | 16.94 | 19.52 | 44196 |
| Replacement | 990.1 | 17.50 | 30.09 | 44716 |
| Container restart | 1034.1 | 16.63 | 24.08 | 44860 |
| New credentials | 1087.2 | 15.82 | 16.80 | 44540 |

A shared runner and loopback traffic make the timing illustrative only.
This run checks behavior after each change. It does not measure availability
during a restart. Use the [per-policy cost benchmark](../../benchmarks/policy-cost.md)
to separate CPU and process memory from HTTP round trips.
