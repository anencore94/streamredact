"""Compile the complete README programs outside the workspace against crates.io."""
import gzip
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class RustQuickstarts(unittest.TestCase):
    def test_gzip_log(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "src").mkdir()
            (project / "src/main.rs").write_bytes(
                (ROOT / "examples/streaming/gzip_log.rs").read_bytes())
            (project / "Cargo.toml").write_text(
                '[package]\nname = "log-filter"\nversion = "0.0.0"\nedition = "2024"\n'
                '[dependencies]\nstreamredact = "=0.4.0"\nflate2 = "=1.1.11"\n', encoding="utf-8")
            subprocess.run(["cargo", "build", "--quiet", "--target-dir", "target"], cwd=project, check=True, timeout=180)

            def run(data):
                return subprocess.run([project / "target/debug/log-filter"], input=data,
                                      capture_output=True, timeout=10)

            raw = "한🙂 DEMO-123456 and DEMO-1234567".encode()
            for cut in range(len(raw) + 1):
                result = run(gzip.compress(raw[:cut]) + gzip.compress(raw[cut:]))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b"groups=1\n")
                self.assertEqual(gzip.decompress(result.stdout), "한🙂 [ID] and DEMO-1234567".encode())
            clean = b"x" * 65536 + b" DEMO-1234567"
            self.assertEqual(gzip.decompress(run(gzip.compress(clean)).stdout), clean)
            broken = gzip.compress(raw) + gzip.compress(b"last")[:-2]
            self.assertNotEqual(run(broken).returncode, 0)

    def test_published_crate(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            binaries = project / "src" / "bin"
            binaries.mkdir(parents=True)
            (project / "Cargo.toml").write_text(
                '[package]\nname = "guide-check"\nversion = "0.0.0"\nedition = "2024"\n'
                '[dependencies]\nstreamredact = "=0.4.0"\n', encoding="utf-8")
            for name, programs in [("CRATE.md", ["quickstart"]), ("README.md", ["excerpt", "scan"])]:
                guide = (ROOT / name).read_text(encoding="utf-8")
                blocks = re.findall(r"^```rust\n(.*?)^```$", guide, re.M | re.S)
                self.assertEqual(len(blocks), len(programs), name)
                for program, code in zip(programs, blocks):
                    (binaries / f"{program}.rs").write_text(code, encoding="utf-8")
            for program in ("quickstart", "excerpt", "scan"):
                with self.subTest(program=program):
                    result = subprocess.run(["cargo", "run", "--quiet", "--bin", program],
                                            cwd=project, stdout=subprocess.PIPE, check=True, timeout=180)
                    expected = b"ticket [ID] closed\n" if program == "quickstart" else b""
                    self.assertEqual(result.stdout, expected)


if __name__ == "__main__":
    unittest.main()
