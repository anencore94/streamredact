"""Live LiteLLM routing, DLP parity and paired loopback performance experiments."""
import argparse
import concurrent.futures
import json
import math
import os
import platform
import random
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from importlib.metadata import distribution, version
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import psutil
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "integration"))
from optional.bifrost_runtime import PROTOCOLS, Provider, transcript
from verify import MASTER_KEY

POLICY = ROOT / "integration" / "gateway-policy.json"
BIN = Path(sys.executable).parent
CLIENT = "test-front-client"
PROTOCOL = {"python": "chat", "supervised": "chat", "front-chat": "chat",
            "front-responses": "responses", "front-rust": "anthropic"}
SEED = 20261211
FRONT_MAX_IN_FLIGHT = 32


class Received:
    """Keep only the latest decoded request when the shared mock appends a body."""
    def __init__(self):
        self.count = 0
        self.last = None
        self.lock = threading.Lock()

    def append(self, item):
        with self.lock:
            self.count += 1
            self.last = item

    def __len__(self):
        return self.count


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def service(command, env, port, log):
    with log.open("w") as output:
        proc = subprocess.Popen(command, env=env, cwd=log.parent, stdout=output, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            deadline = time.monotonic() + 95
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.3):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError(f"{command[0]} did not start")
            yield psutil.Process(proc.pid)
        except Exception:
            print(log.read_text(errors="replace")[-4000:].replace(MASTER_KEY, "[mock key]"), file=sys.stderr)
            raise
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=15)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


def config(mock_port, guarded):
    origin = f"http://127.0.0.1:{mock_port}"
    models = [{"model_name": model, "litellm_params": {
        "model": model, "api_base": base, "api_key": key}}
        for model, base, key in ((PROTOCOLS["chat"][1], origin + "/v1", "sk-test-mock"),
                                 (PROTOCOLS["anthropic"][1], origin, "sk-ant-test-mock"))]
    doc = {"model_list": models, "general_settings": {"master_key": MASTER_KEY}}
    if guarded:
        settings = json.loads(POLICY.read_text())
        settings["dlp_agent_mode"] = True
        doc["guardrails"] = [{"guardrail_name": "streamredact", "litellm_params": {
            "guardrail": "streamredact_adapter.litellm.StreamRedact", "mode": "pre_call",
            "default_on": True, **settings}}]
    return doc


@contextmanager
def endpoint(route, mock_port, guarded, *, installed=None):
    with TemporaryDirectory(prefix="streamredact-routes-") as tmp, ExitStack() as stack:
        directory = Path(tmp)
        port = free_port()
        native = route == "front-rust"
        path = directory / "config.yaml"
        path.write_text(yaml.safe_dump(config(mock_port, guarded and not route.startswith("front-"))))
        env = {k: os.environ[k] for k in ("PATH", "HOME", "SYSTEMROOT") if k in os.environ}
        env.update({"LITELLM_MASTER_KEY": MASTER_KEY, "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                    "LITELLM_TELEMETRY": "False", "DO_NOT_TRACK": "1",
                    "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
                    "NO_PROXY": "127.0.0.1,localhost"})
        if installed is not None:
            env["PYTHONPATH"] = str(installed.resolve())
        if native:
            env.update(LITELLM_CONFIG=str(path), HOST="127.0.0.1", PORT=str(port))
            cmd = [BIN / "litellm-gateway"]
        else:
            env["LITELLM_RUST_FIRST"] = "0" if route == "python" else "1"
            cmd = [BIN / "litellm", "--config", str(path), "--host", "127.0.0.1", "--port", str(port)]
        roots = [stack.enter_context(service(cmd, env, port, directory / "litellm.log"))]
        key = MASTER_KEY
        if guarded and route.startswith("front-"):
            upstream = f"http://127.0.0.1:{port}"
            port = free_port()
            env.update(STREAMREDACT_CLIENT_TOKEN=CLIENT, STREAMREDACT_UPSTREAM_TOKEN=MASTER_KEY)
            cmd = [BIN / "streamredact-gateway", "--gateway", "litellm", "--protocol", PROTOCOL[route],
                   "--model", PROTOCOLS[PROTOCOL[route]][1], "--base-url", upstream, "--port", str(port),
                   "--policy", str(POLICY), "--max-in-flight", str(FRONT_MAX_IN_FLIGHT)]
            roots.append(stack.enter_context(service(cmd, env, port, directory / "front.log")))
            key = CLIENT
        yield f"http://127.0.0.1:{port}", key, roots


def payload(protocol, field, size, *, deny=False, stream=False):
    marker = "DEMO-123456" if deny else "DEMO-12345X"
    text = ("public log. " * (size // 12 + 1))[:size-len(marker)-1] + " " + marker
    if field == "text":
        data = {"model": PROTOCOLS[protocol][1], "stream": stream,
                "messages": [{"role": "user", "content": text}]}
        if protocol == "responses":
            data.pop("messages")
            data.update(input=text, store=False)
        if protocol == "anthropic":
            data["max_tokens"] = 64
    else:
        data = json.loads(transcript(protocol, result=text if field == "result" else "public README",
                                     stream=stream))
        if field == "argument":
            if protocol in ("chat", "responses"):
                args = json.dumps({"path": text})
                if deny:
                    args = args.replace("DEMO-1", r"DEMO-\u0031")
                if protocol == "chat":
                    data["messages"][1]["tool_calls"][0]["function"]["arguments"] = args
                else:
                    data["input"][1]["arguments"] = args
            else:
                data["messages"][1]["content"][0]["input"]["path"] = text
    raw = json.dumps(data, separators=(",", ":")).encode()
    if protocol == "anthropic" and field == "argument" and deny:
        raw = raw.replace(b"DEMO-1", br"DEMO-\u0031")
    return raw


def post(client, endpoint, protocol, raw):
    url, key, _ = endpoint
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    if protocol == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if key == CLIENT:
            headers["x-api-key"] = key
    return client.post(url + PROTOCOLS[protocol][0], content=raw, headers=headers)


def ready(client, target, protocol):
    deadline = time.monotonic() + 100
    while True:
        try:
            resp = post(client, target, protocol, payload(protocol, "text", 128))
            if resp.status_code == 200:
                return resp
            if resp.status_code not in (502, 503, 504):
                raise RuntimeError(f"readiness HTTP {resp.status_code}: {resp.text[:300]}")
        except httpx.TransportError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("provider readiness timed out")
        time.sleep(.25)


def verify(client, target, mock, route, guarded):
    protocol = PROTOCOL[route]
    rows = []
    for field in ("text", "argument", "result"):
        for stream in (False, True):
            for deny in (False, True):
                raw = payload(protocol, field, 1 << 20 if field in ("argument", "result") else 1024, deny=deny, stream=stream)
                before = mock.snapshot()
                resp = post(client, target, protocol, raw)
                after = mock.snapshot()
                delta = [b-a for a, b in zip(before, after)]
                serving = resp.headers.get("x-litellm-gateway", "")
                if (route == "supervised" or (route in ("front-chat", "front-responses") and not guarded)) and serving.partition(";")[0] != "python":
                    raise RuntimeError(f"expected supervised Python, got {serving!r}")
                blocked = guarded and deny
                reason = b"Request matched DLP policy"
                if blocked:
                    ok = resp.status_code == 400 and reason in resp.content and delta == [0, 0, 0]
                else:
                    ok = (resp.status_code == 200 and delta[2] == 1 and delta[1] > 0 and
                          (b"[DONE]" if stream and protocol == "chat" else
                           b"response.completed" if stream and protocol == "responses" else
                           b"message_stop" if stream else b'"ok"') in resp.content)
                if ok and not blocked and not deny:
                    path, received = mock.bodies.last
                    ok = path == PROTOCOLS[protocol][0] and "DEMO-12345X" in json.dumps(received)
                if not ok:
                    raise RuntimeError(f"{route=} {field=} {stream=} {deny=} {guarded=}: "
                                       f"{resp.status_code} {serving=} {delta=} {resp.text[:400]}")
                rows.append({"field": field, "stream": stream, "fixture_hit": deny,
                             "status": resp.status_code, "mock_connections": delta[0], "mock_bytes": delta[1],
                             "mock_requests": delta[2], "serving_header": serving})
    return rows


def process_usage(roots):
    procs = {p.pid: p for root in roots for p in (root, *root.children(recursive=True))}
    cpu = rss = 0
    for proc in procs.values():
        with proc.oneshot():
            times = proc.cpu_times()
            cpu += times.user + times.system
            rss += proc.memory_info().rss
    return cpu, rss


def timings(ms, elapsed):
    ordered = sorted(ms)
    return {"samples": len(ms), "p50_ms": statistics.median(ms),
            "p95_ms": ordered[math.ceil(.95 * len(ms)) - 1],
            "p99_ms": ordered[math.ceil(.99 * len(ms)) - 1], "requests_s": len(ms) / elapsed}


def measure(client, target, protocol, raw, clients, count, mock, blocked, expected_route):
    def one(_):
        start = time.perf_counter_ns()
        response = post(client, target, protocol, raw)
        ms = (time.perf_counter_ns() - start) / 1e6
        if response.status_code != (400 if blocked else 200):
            raise RuntimeError(f"timed call returned {response.status_code}: {response.text[:240]}")
        if expected_route and response.headers.get("x-litellm-gateway", "").partition(";")[0] != expected_route:
            raise RuntimeError("timed call changed serving route")
        return ms

    roots = target[2]
    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
        list(pool.map(one, range(clients)))
        before = mock.snapshot()
        cpu, rss = process_usage(roots)
        peak = [rss]
        done = threading.Event()

        def sample():
            while not done.wait(.05):
                peak[0] = max(peak[0], process_usage(roots)[1])

        sampler = threading.Thread(target=sample)
        sampler.start()
        try:
            start = time.perf_counter()
            ms = list(pool.map(one, range(count)))
            elapsed = time.perf_counter() - start
        finally:
            done.set()
            sampler.join()
        end_cpu, end_rss = process_usage(roots)
        after = mock.snapshot()
    connections, nbytes, deliveries = (b-a for a, b in zip(before, after))
    if (blocked and (connections, nbytes, deliveries) != (0, 0, 0)) or (
            not blocked and (deliveries != count or nbytes <= 0)):
        raise RuntimeError(f"unexpected timed deliveries: {connections=} {nbytes=} {deliveries=}")
    return {**timings(ms, elapsed), "latency_ms": ms, "cpu_ms_per_request": (end_cpu - cpu) * 1000 / count,
            "sampled_peak_rss_mib": max(peak[0], end_rss) / 2**20, "mock_requests": deliveries,
            "mock_bytes": nbytes, "mock_connections": connections}


def check_install(published):
    """A checkout and PyPI wheel can legitimately have the same version."""
    package = distribution("streamredact")
    origin = package.read_text("direct_url.json")
    if published:
        if origin or package.version != "0.3.0":
            raise ValueError("expected the indexed StreamRedact 0.3.0 wheel")
    elif not origin or json.loads(origin).get("url", "").rstrip("/") != (ROOT / "bindings/python").as_uri():
        raise ValueError("expected a local install from this checkout's bindings/python")


def run(args):
    published = args.package == "published"
    builds = {key: version(key) for key in ("litellm", "litellm-proxy", "streamredact", "psutil", "httpx")}
    check_install(published)
    if published and args.route.startswith("front-"):
        raise ValueError(f"package/route mismatch: {builds}")
    protocol = PROTOCOL[args.route]
    out = {"schema": 1, "route": args.route, "package": args.package, "protocol": protocol,
           "versions": builds, "python": platform.python_version(), "platform": platform.platform(),
           "commit": os.environ.get("GITHUB_SHA") or subprocess.check_output(
               ["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip(),
           "front_max_in_flight": FRONT_MAX_IN_FLIGHT if args.route.startswith("front-") else None,
           "runner_image": os.environ.get("ImageVersion"), "seed": SEED, "profile": args.profile,
           "policy": json.loads(POLICY.read_text()), "contract": {}, "measurements": []}
    rng = random.Random(SEED)
    with Provider() as mock, ExitStack() as stack, httpx.Client(timeout=35, trust_env=False) as client:
        mock.bodies = Received()
        server = threading.Thread(target=mock.serve_forever, daemon=True)
        server.start()
        stack.callback(server.join)
        stack.callback(mock.shutdown)
        arms = {}
        for arm in ("baseline", "guarded"):
            guarded = arm == "guarded"
            target = stack.enter_context(endpoint(args.route, mock.server_port, guarded))
            ready(client, target, protocol)
            out["contract"][arm] = verify(client, target, mock, args.route, guarded)
            if args.route == "supervised":
                # The same otherwise-native Messages request changes host solely with the guardrail config.
                before = mock.snapshot()
                probe = post(client, target, "anthropic", payload("anthropic", "text", 128))
                after = mock.snapshot()
                serving = probe.headers.get("x-litellm-gateway", "")
                if ((guarded and (serving != "python; reason=settings" or probe.status_code != 400 or
                                  b"Unsupported DLP input" not in probe.content or before != after)) or
                        (not guarded and (serving != "rust" or probe.status_code != 200 or after[2] != before[2]+1))):
                    raise RuntimeError(f"unexpected Messages route: {arm=} {probe.status_code=} {serving=}")
                out.setdefault("messages_routing_probe", {})[arm] = {"header": serving, "status": probe.status_code}
            arms[arm] = target
        sizes = (1024, 65536, 1048576) if args.profile == "full" else (1024,)
        concurrencies = (1, 8) if args.profile == "full" else (1,)
        count = args.requests or (96 if args.profile == "full" else 4)
        for size in sizes:
            for field in ("text", "argument", "result"):
                for hit in (False, True):
                    raw = payload(protocol, field, size, deny=hit)
                    for clients in concurrencies:
                        for arm in rng.sample(list(arms), len(arms)):
                            blocked = arm == "guarded" and hit
                            metrics = measure(client, arms[arm], protocol, raw, clients, count, mock, blocked,
                                              "python" if args.route == "supervised" else None)
                            out["measurements"].append({"arm": arm, "field": field, "fixture_hit": hit,
                                "field_bytes": size, "body_bytes": len(raw), "clients": clients,
                                "expected_block": blocked, **metrics})
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", choices=PROTOCOL, required=True)
    parser.add_argument("--package", choices=["published", "checkout"], required=True)
    parser.add_argument("--profile", choices=["smoke", "full"], default="smoke")
    parser.add_argument("--requests", type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.requests is not None and args.requests < (8 if args.profile == "full" else 1):
        parser.error("use at least one request per concurrent client")
    report = run(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{args.route} / {args.package}: {sum(map(len, report['contract'].values()))} wire checks, "
          f"{len(report['measurements'])} measured cases")
