# StreamRedact 0.4.0 on Linux x86_64

The [endurance workflow](https://github.com/anencore94/streamredact/actions/runs/50966535206)
ran three synthetic workloads concurrently at [65ea93e](https://github.com/anencore94/streamredact/tree/65ea93eff9f641f9287e04504981a73a06d56f33).
The installed x86_64 wheel has the same SHA-256 in [the run](wheel.sha256) and
[the release manifest](https://github.com/anencore94/streamredact/releases/download/v0.4.0/SHA256SUMS).

| Workload | Duration | Observations | Largest sampled RSS |
| --- | ---: | --- | ---: |
| [Rust scanner](soak.csv) | 3,600 s | 4,299,720 fields and 72,648,069,120 bytes | 4,136 KiB |
| [ASGI slot saturation](slots.csv) | 1,800 s | 3,586 cycles and 25,102 streams closed | 39,988 KiB |
| [LiteLLM and a loopback provider](gateway-soak.jsonl) | 1,801 s | 3,604 allowed, 3,604 denied | 586,320 KiB across child processes |

The [proxy driver](../../gateway_soak.py) alternates groups of four allowed and
denied requests across Chat Completions, Messages and Responses, with and
without streaming. It splits the synthetic identifier across adjacent tool
results and checks the provider counters after every group. Allowed calls sent
2,044,050 body bytes in total. Denied groups caused zero provider calls and
zero provider body bytes. This applies to full request checks before dispatch.
A reply check cannot undo a request that was already forwarded.

These runs test sustained correctness. RSS samples can miss spikes. The proxy
numbers include LiteLLM and the ASGI check uses in-process transport.
For separate measurements see [policy costs](../../policy-cost.md) and
[single-Pod NGINX load](../../../integration/kind/README.md).

From the repository root, validate the raw counters with the same script as CI.

```sh
python3 benchmarks/check_soak.py benchmarks/results/0.4.0
```

The output must match [summary.json](summary.json). To repeat the workloads,
run the [candidate workflow](../../../.github/workflows/candidate-wheels.yml)
with the endurance input enabled. Compare the revision and wheel digest before
attributing results to a release.
