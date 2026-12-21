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
