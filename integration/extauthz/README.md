# Envoy HTTP authorization before routing

Use this loopback example for small, complete JSON requests. Envoy's HTTP
`ext_authz` filter sends the buffered bytes to a local Go service over gRPC.
The service calls the native Rust engine before returning an allow decision.
This does not modify bodies or authenticate callers. Put authentication and
trusted rewrites first. Do not route around the filter or rewrite the body
after authorization.

On an isolated Linux host with Docker, Go and Rust, run from the checkout root.

```sh
rustup component add llvm-tools-preview
scripts/build-go-native.sh
integration/extauthz/check.sh
```

The [live test](test_live.py) uses an actual Envoy container with host networking
and a synthetic HTTP witness. All three services bind loopback. For a custom
deployment run `go build -tags streamredact_native -o authz .` here and launch
`./authz -policy /etc/streamredact/policy.json` in Envoy's network namespace.
Replace the witness cluster with your authenticated TLS upstream.
The service receives headers and body in plaintext on loopback. Do not expose
this listener outside a trusted namespace.

Keep [the filter settings](envoy.yaml) together. Use `pack_as_bytes`, disallow
partial messages, cap requests at 1 MiB and keep failure mode closed. The example
requires a matching Content-Length, POST, exact path, application/json and no
Content-Encoding. Chunked or compressed uploads are unsupported. The guard
inspects decoded JSON fields independently, including nested JSON strings.
It does not validate the Chat schema, inspect HTTP header values for secrets
or join matches across fields. Only requests are covered. No response filtering.
