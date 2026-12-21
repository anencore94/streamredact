"""Time the installed named request masker on a decoded synthetic field."""
import argparse
import math
from pathlib import Path
import tempfile
import statistics
import time

from streamredact_adapter.findings import NamedRules


def main(settings):
    print("bytes,rules,hits_per_KiB,samples,p50_us,p95_us,p99_us,cpu_mean_us")
    for count in (1, 16):
        patterns = [f"T{i:02}-[0-9]{{6}}" for i in range(count)]
        rules = NamedRules({"dlp_patterns": patterns, **settings})
        value = f"T{count-1:02}-123456"
        name = f"pattern/{count-1}"
        for size in (1024, 65536, 1048576):
            for hits in (0, 1, 32):
                block = ((value + " ") * hits).ljust(1024, "x")
                text = block * (size // 1024)
                expected = text.replace(value, f"[REDACTED:{name}]"), [name] * (hits * size // 1024)
                wall = []
                cpu = []
                for i in range(105):
                    work = time.process_time_ns()
                    start = time.perf_counter_ns()
                    result = rules.mask(text)
                    elapsed = time.perf_counter_ns() - start
                    used = time.process_time_ns() - work
                    if result != expected:
                        raise ValueError("incorrect result or rule names")
                    if i >= 5:
                        wall.append(elapsed / 1000)
                        cpu.append(used / 1000)
                wall.sort()
                metrics = (statistics.median(wall), *(wall[math.ceil(q * len(wall))-1] for q in (.95, .99)),
                           statistics.mean(cpu))
                print(size, count, hits, len(wall), *(round(x, 3) for x in metrics), sep=",", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-code", action="store_true", help="also check a protected code fragment")
    if parser.parse_args().with_code:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.py"
            source.write_text("abcdefghijklmnopqrstuvwxyz012345")
            main({"dlp_code_files": [str(source)], "dlp_code_width": 32})
    else:
        main({})
