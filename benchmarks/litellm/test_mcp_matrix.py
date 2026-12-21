"""Check the archived MCP matrices and exercise the report's integrity checks."""
import csv
from pathlib import Path
import tempfile
import unittest

import mcp_matrix as matrix


class TestMatrix(unittest.TestCase):
    def test_archives(self):
        for label, a, b in (*matrix.PAIRS, ("stream", "stream-before", "stream-after")):
            with self.subTest(label=label):
                left, right = (matrix.read(matrix.HERE / f"{name}.csv", 200) for name in (a, b))
                self.assertEqual(left.keys(), right.keys())

    def test_latency_archive(self):
        cases = {"varied": (16384, 4, 4096), "transition": (16384, 4, 4096),
                 "early": (1048576, 4, 512), "integer": (1048576, 1, 512)}
        for build in ("before", "after"):
            remaining = {(i, engine, case) for i in range(6)
                         for engine in ("installed", "orjson") for case in cases}
            with (matrix.HERE / "unicode-tools" / "latency" / f"{build}.csv").open() as source:
                for row in csv.DictReader(source):
                    case = row["case"]
                    remaining.remove((int(row["repeat"]), row["engine"], case))
                    self.assertEqual(tuple(int(row[k]) for k in ("bytes", "workers", "samples")), cases[case])
                    self.assertEqual(row["decision"], "deny" if case == "early" else "allow")
                    self.assertTrue(0 < float(row["p50"]) <= float(row["p95"]) <= float(row["p99"]))
            self.assertFalse(remaining)

    def test_unicode_comparisons(self):
        for order in ("forward", "reverse"):
            for suite, workload, samples in (("irregular", "irregular-installed", 128),
                                             ("regular", "prefix-after-installed", 200)):
                with self.subTest(order=order, suite=suite):
                    folder = matrix.HERE / "unicode-tools" / order
                    keys = [matrix.read(folder / f"{suite}-{engine}.csv", samples, workload=workload).keys()
                            for engine in ("before", "after", "orjson")]
                    self.assertEqual(keys[0], keys[1])
                    self.assertEqual(keys[1], keys[2])

    def test_corruption(self):
        source = matrix.HERE / "response-direct.csv"
        with source.open(newline="") as file:
            rows = list(csv.DictReader(file))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / source.name

            def reject(data):
                with path.open("w", newline="") as file:
                    writer = csv.DictWriter(file, fieldnames=rows[0])
                    writer.writeheader()
                    writer.writerows(data)
                with self.assertRaises(ValueError):
                    matrix.read(path, 200)

            reject(rows[:-1])
            reject(rows + rows[:1])
            for field, bad in (("selection", "dump"), ("samples", "0"), ("decision", "deny"),
                               ("p95_us", "0.001"), ("calls_s", "nan"), ("cpu_us", "inf"),
                               ("cumulative_rss_mib", "-1"), ("output_items", "2")):
                with self.subTest(field=field):
                    reject([{**rows[0], field: bad}, *rows[1:]])
            reject([{**r, "decision": "allow"} for r in rows])


if __name__ == "__main__":
    unittest.main()
