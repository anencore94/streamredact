"""Run the independent Go SDK client against a real Python MCP HTTP endpoint."""
from pathlib import Path
import subprocess
import sys

from streamredact_adapter.mcp_extension import GoInterceptorExtension

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_mcp_client import service

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples/mcp"))
    from finance import PAN, CREDENTIAL

    extension = GoInterceptorExtension([r"DEMO-[0-9]{6}", PAN, CREDENTIAL])
    with service(extensions=[extension]) as (url, _, calls):
        subprocess.run([sys.argv[1], url], check=True, timeout=25)
        if calls:
            raise AssertionError("interceptor service unexpectedly dispatched a tool")

    class TestPolicy(GoInterceptorExtension):
        def _dispatch(self, method, params):
            result = super()._dispatch(method, params)
            if method == "interceptors/list" and self.scenario == "missing-hook":
                result["interceptors"].pop()
            if method == "interceptor/invoke" and self.scenario == "conflicting-mask":
                if "mutation" in result:
                    result["payload"] = params["payload"]
            elif method == "interceptor/invoke" and self.scenario in ("error-message", "error-severity", "warning"):
                if "validation" in result:
                    if self.scenario == "error-severity":
                        result["validation"]["severity"] = "error"
                    else:
                        severity = "warn" if self.scenario == "warning" else "error"
                        result["validation"]["messages"] = [{"severity": severity, "message": "review"}]
            elif method == "interceptor/invoke":
                # Simulate a server that returns only the draft's flat fields.
                result.pop("validation" if self.scenario == "missing" else "mutation", None)
            return result

    broken = TestPolicy([r"DEMO-[0-9]{6}", PAN, CREDENTIAL])
    for scenario, expected in [("deny", []), ("card-deny", []), ("card-mask", ["statement"]),
                               ("error-message", []), ("error-severity", []), ("warning", ["public"]),
                               ("missing", []), ("missing-hook", []), ("clean", ["public"]),
                               ("mask", ["secret"]), ("embedded", ["embedded"]),
                               ("error", ["error"]), ("missing-mask", ["secret"]),
                               ("conflicting-mask", ["statement"])]:
        broken.scenario = scenario
        policy = broken if scenario.startswith(("missing", "error-", "warning", "conflicting-mask")) else extension
        with service(extensions=[policy]) as (url, _, _), service() as (target, posts, calls):
            subprocess.run([sys.argv[1], url, target, scenario], check=True, timeout=25)
            if calls != expected or (not expected and posts):
                raise AssertionError(f"unexpected target traffic in {scenario}")
    print("PASS Go chain and independent MCP target")
