# MCP gateway measurements

Apple M2, macOS arm64, Python 3.12.11, native release build, Go 1.27.4.
Synthetic local observations. Use the [integration instructions](../../docs/mcp-gateway.md)
to build from the checkout first.

```sh
python -m pip install 'cpex-pii-filter==0.3.12'
python benchmarks/mcp/run.py
(cd bindings/go && go test -tags streamredact_native -run '^$' -bench BenchmarkRelay -benchtime=5x ./mcprelay)
```

## Decoded hooks and raw JSON

[Runner](run.py) · [26 measured rows](apple-m2.csv)

One text block contains one synthetic address per KiB or a near miss with
a space in place of @. Each row runs in a new process. One untimed validation
pass checks the SHA-256 of the entire expected output, then five measured
calls give median elapsed, first output and process CPU milliseconds. All 13
positive and 13 negative fixtures matched exactly. Mismatch columns count
incorrect fixture outputs. These fixtures do not estimate real-world recall.

| Text | CPEX email only | StreamRedact hook | Raw JSON transform | First raw write |
| --- | ---: | ---: | ---: | ---: |
| 1 KiB | 0.0162 ms | 0.0163 ms | 0.0042 ms | 0.0037 ms |
| 64 KiB | 0.0248 ms | 0.0791 ms | 0.0341 ms | 0.0076 ms |
| 1 MiB | 0.2790 ms | 0.7076 ms | 0.4854 ms | 0.0077 ms |
| 10 MiB | 2.3999 ms | 7.2281 ms | 4.9995 ms | 0.0086 ms |
| 100 MiB | outside comparison | outside comparison | 51.8841 ms | 0.0196 ms |

The table shows positives. At 1 MiB the CPEX email detector was faster on
matches. On near misses the hook took 0.6280 ms versus 1.3585 ms for CPEX.
CPEX uses its email detector with ten other detectors disabled. StreamRedact
uses a narrow synthetic pattern and checks the result again. The two policies
have different coverage. Hook timings start with decoded payloads and end
when the plugin returns. No gateway, dispatch, network or serialization is timed.

The wire row reads an in-memory JSON-RPC envelope and writes to a counting
sink that discards timed output. The first write can be a JSON prefix.
Peak RSS includes Python, imported plugins, fixture construction and input.
It is unsuitable for estimating incremental engine memory. The 100 MiB row
exercises only the transformer beyond the PII plugin's default 10 MiB text
limit and the relay's 16 MiB document limit.

## Native relay

[Loopback benchmark](../../bindings/go/mcprelay/relay_test.go) ·
[Initial run](relay-before.txt) · [Final run](relay.txt)

Each operation calls the Go handler in process with a safe request, dispatches
to a loopback HTTP server, masks two fields, validates the reply and writes to
a response recorder. Text padding indicates workload size. The first client
write waits for the full decision. Numbers below are five-operation means.
Allocation totals include the test harness and server. They measure cumulative
Go allocations per operation, excluding native allocations and peak RSS.

| Padding | JSON | SSE | JSON allocated | SSE allocated |
| --- | ---: | ---: | ---: | ---: |
| 1 KiB | 0.51 ms | 0.30 ms | 0.088 MB | 0.081 MB |
| 64 KiB | 0.77 ms | 0.90 ms | 0.69 MB | 0.90 MB |
| 1 MiB | 5.51 ms | 6.89 ms | 9.71 MB | 12.73 MB |
| 10 MiB | 37.19 ms | 62.11 ms | 88.67 MB | 109.24 MB |

The initial version decoded full SSE results twice and grew buffers dynamically.
The final version checks the event method before decoding the terminal result,
preallocates output and uses known JSON content lengths. For 10 MiB SSE the
initial run used 186.83 MB per operation and 79.08 ms. Small JSON cases were
slower on the second run. Five iterations cannot establish timing significance.
