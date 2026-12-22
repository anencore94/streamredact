"""Optional standalone gateway operations. No payloads, rule names or paths in telemetry."""
import asyncio
import logging
from pathlib import Path
import stat
from time import monotonic
from urllib.parse import urlsplit

from .model import _ModelPolicy
from .rules import load_agent_policy

_LOG = logging.getLogger(__name__)


class PolicyFile:
    """One polling task per ASGI lifespan. Publish only a complete route-specific guard."""

    def __init__(self, path, model, protocol):
        self.path = Path(path)
        self.model = model
        self.protocol = protocol
        self.failed = False
        self.rejected = None
        self.version, self.current = self._load(None)

    def _version(self):
        info = self.path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular policy file")
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size

    def _load(self, previous):
        version = self._version()
        if version == previous:
            return None
        if self.rejected and self.rejected[0] == version and monotonic() < self.rejected[1]:
            raise ValueError("Unchanged invalid policy")
        try:
            candidate = _ModelPolicy(load_agent_policy(self.path), self.model, self.protocol)
        except ValueError:
            # Retry transient reference-file failures, but avoid hot-looping on bad regexes.
            self.rejected = (version, monotonic() + 30)
            raise
        if self._version() != version:
            raise ValueError("Policy changed during compilation")
        return version, candidate

    async def refresh(self, metrics=None):
        try:
            change = await asyncio.to_thread(self._load, self.version)
        except Exception:
            if not self.failed:
                _LOG.warning("Policy reload rejected. Keeping the last working policy")
            self.failed = True
            outcome = "rejected"
        else:
            if change is None and not self.failed:
                return
            if change is not None:
                self.version, self.current = change
            self.rejected = None
            self.failed = False
            outcome = "applied" if change is not None else "restored"
            _LOG.info("Gateway policy %s", outcome)
        if metrics is not None:
            metrics.reload(outcome)

    async def watch(self, period, metrics):
        while True:
            await asyncio.sleep(period)
            await self.refresh(metrics)


class GatewayMetrics:
    """Fixed-cardinality instruments. The caller owns the meter provider."""

    def __init__(self, meter, protocol):
        self.protocol = protocol
        self.decisions = meter.create_counter("streamredact.gateway.decisions", unit="{decision}")
        self.duration = meter.create_histogram("streamredact.gateway.inspection.duration", unit="s")
        self.reloads = meter.create_counter("streamredact.gateway.policy.reloads", unit="{reload}")

    def decision(self, outcome, seconds):
        attrs = {"protocol": self.protocol, "outcome": outcome}
        try:
            self.decisions.add(1, attrs)
            self.duration.record(seconds, attrs)
        except Exception:
            _LOG.warning("Gateway metrics recording failed")

    def reload(self, outcome):
        try:
            self.reloads.add(1, {"protocol": self.protocol, "outcome": outcome})
        except Exception:
            _LOG.warning("Policy metrics recording failed")


def otlp_provider(endpoint):
    """A private provider for the CLI. Do not replace the application's global provider."""
    url = urlsplit(endpoint)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or not url.path or url.port == 0 or url.netloc.endswith(":")
            or not (url.scheme == "https" or
                    (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("Expected an HTTPS metrics URL or a loopback HTTP URL with a path")
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource

    exporter = OTLPMetricExporter(endpoint=endpoint, timeout=3)
    reader = PeriodicExportingMetricReader(exporter, export_interval_millis=10000)
    return MeterProvider(resource=Resource({"service.name": "streamredact-gateway"}),
                         metric_readers=[reader], shutdown_on_exit=False)
