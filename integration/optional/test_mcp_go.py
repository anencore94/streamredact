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
