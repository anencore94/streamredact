"""Run the independent Go SDK client against a real Python MCP HTTP endpoint."""
from pathlib import Path
import subprocess
import sys

from streamredact_adapter.mcp_extension import GoInterceptorExtension

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_mcp_client import service

    extension = GoInterceptorExtension([r"DEMO-[0-9]{6}"])
    with service(extensions=[extension]) as (url, _, calls):
        subprocess.run([sys.argv[1], url], check=True, timeout=25)
        if calls:
            raise AssertionError("interceptor service unexpectedly dispatched a tool")

    class Incomplete(GoInterceptorExtension):
        def _dispatch(self, method, params):
            result = super()._dispatch(method, params)
            if method == "interceptors/list" and self.scenario == "missing-hook":
                result["interceptors"].pop()
            if method == "interceptor/invoke":
                # Simulate a server that returns only the draft's flat fields.
                result.pop("validation" if self.scenario == "missing" else "mutation", None)
            return result

    broken = Incomplete([r"DEMO-[0-9]{6}"])
    for scenario, expected in [("deny", []), ("missing", []), ("missing-hook", []), ("clean", ["public"]),
                               ("mask", ["secret"]), ("embedded", ["embedded"]),
                               ("error", ["error"]), ("missing-mask", ["secret"])]:
        broken.scenario = scenario
        policy = broken if scenario.startswith("missing") else extension
        with service(extensions=[policy]) as (url, _, _), service() as (target, posts, calls):
            subprocess.run([sys.argv[1], url, target, scenario], check=True, timeout=25)
            if calls != expected or (not expected and posts):
                raise AssertionError(f"unexpected target traffic in {scenario}")
    print("PASS Go chain and independent MCP target")
