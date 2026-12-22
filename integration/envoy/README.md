# Inspect requests and mask responses with Envoy ext_proc

Use this example when a proxy needs to transform a reply. For request-only
authorization see [ext_authz](../extauthz/README.md). Both examples keep the
decision ahead of the HTTP router. Neither implements user authentication.

On a disposable Linux Docker host with Go and Rust, run from the checkout root.

```sh
rustup component add llvm-tools-preview
scripts/build-go-native.sh
integration/envoy/check.sh
```

The script runs loopback gRPC tests and starts a real Envoy container with host
networking. A recording upstream checks exact request bodies. A matching JSON
string in an allowed response must arrive masked, including escaped characters.
A matched key must withhold the original body.

For a local deployment build from this directory after building the native archive.

```sh
go build -tags streamredact_native -o processor .
./processor -policy policy.json
```

Use [envoy.yaml](envoy.yaml) or run `docker compose up` here on Linux. Bindings
are local. Envoy listens on 10000, calls the processor on 50051 and sends
accepted requests to 18080. Keep the processor on trusted loopback. Envoy
passes headers as well as bodies to it over plaintext gRPC. Replace the demo
policy and upstream, require independent authentication and TLS, cap concurrent
requests and place trusted rewrites ahead of the processor.

- The route is `/v1/chat/completions`. Keep both body modes BUFFERED, header
  callbacks enabled and failure_mode_allow false. Each direction defaults to
  4 MiB. Account for multiple copies per active stream. This example is unsuitable
  for SSE, compression, interactive streams or binary payloads.
- Use UTF-8 plain text or JSON. Label JSON correctly. Plain text is scanned as
  bytes. JSON keys, numbers and decoded strings are inspected independently.
  No matches across fields. It does not inspect headers, trailers, query strings
  or URLs for secrets, validate a Chat schema or enforce an authorization policy.
- Only request blocking can guarantee zero provider body bytes. For replies,
  the provider has already received the request. Matching text and JSON string
  values are masked and checked again. JSON formatting may change. Matches in
  keys, unsupported encodings, unsafe residuals and unmaskable values withhold
  the original body. A replacement can retain the upstream success status.
  Do not rely on status alone. Do not transform signed or cached responses.
- Use `-mask-responses=false` to withhold matching replies. Choose byte limits
  with `-max-request-bytes` and `-max-response-bytes` and align Envoy limits.
  Do not forward traffic on a scanner error or register routes bypassing the filter.

Range requests, partial responses and HTTP trailers are unsupported. Declared
trailers and range headers cause rejection. A body lacking the final stream
flag is withheld even if the next message would have been trailers. Keep
trailer-bearing routes out of this deployment.
