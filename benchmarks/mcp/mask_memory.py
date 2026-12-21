"""Peak Python allocations while masking a warmed, decoded text field."""
import tracemalloc

from streamredact_adapter.interceptors import ToolPolicy


def main():
    policy = ToolPolicy(["DEMO-[0-9]{6}"])
    print("hits,fill,input_bytes,peak_python_bytes")
    for count in (1, 32):
        for fill in ("x", "한", "🙂"):
            prefix = "DEMO-123456 " * count
            data = (prefix + fill * ((1024 - len(prefix)) // len(fill.encode()))) * 1024
            expected = data.replace("DEMO-123456", "[REDACTED]")
            policy._mask(data)
            tracemalloc.start()
            try:
                out = policy._mask(data)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            if out != expected:
                raise AssertionError("incorrect marker or changed surrounding text")
            print(count * 1024, fill, len(data.encode()), peak, sep=",")


if __name__ == "__main__":
    main()
