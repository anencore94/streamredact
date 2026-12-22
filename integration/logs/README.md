# Mask JSON logs from stock exporters

Use a local HTTP hop when an existing Fluent Bit or OpenTelemetry Collector
installation can send JSON to a loopback endpoint. The example reads the
whole batch, decodes JSON, masks matching spans in string values using
StreamRedact and serializes the result. Connect only the downstream loopback
receiver to the external log service. Remove parallel outputs and fallback
routes. Earlier buffers, local files and logs can still contain original data.

```sh
python -m pip install ./bindings/python
python -I integration/logs/forwarder.py --listen 127.0.0.1:4319 \
  --otlp-upstream http://127.0.0.1:14318/v1/logs \
  --fluent-upstream http://127.0.0.1:14319/v1/fluent
```

Start both downstream receivers first or omit the unused flag. The default
pattern masks `DEMO-123456` and preserves `DEMO-1234567`. Supply repeated
`--pattern` options to replace it. Use synthetic data until you validate your
rules and the redacted output with the real backend.

- [Fluent Bit](fluent-bit.conf) sends dummy records with the HTTP output and
  `Format json` to `/v1/fluent`. Replace the input and tag for your source.
- [Collector](otel-collector.yaml) sends logs to `/v1/logs` with OTLP/HTTP
  JSON and compression disabled. Configure limits at the receiver as well.
  This HTTP hop is independent of a custom Collector build.

Only trusted local senders should reach this sample. It has no authentication,
TLS termination or concurrency admission control. It accepts a single UTF-8 JSON
document with Content-Length up to 1 MiB, 4,096 records and nesting depth 32.
It rejects duplicate JSON keys, sensitive field names or OTLP attribute keys,
OTLP bytesValue, compressed or chunked requests and output above 2 MiB.
It checks selected structural constraints without full OTLP schema validation.
Numbers, metadata headers, encoded content and matches spanning fields are
outside its string policy. A match in a typed string such as an ID can invalidate
the destination schema. No retries or durable delivery are provided. Inspect
downstream delivery separately because a 2xx response may include partial success.

Run `python -I integration/logs/test_logs_forwarder.py -v` after installing the
binding. On a disposable Linux Docker host, run
`python -I integration/logs/test_containers.py -v` to test the two actual
exporters with host networking, local ports 4317–4319 and a recording server.
