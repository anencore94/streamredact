"""Check the documented gate using the installed wheel and a real HTTP sink."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples"))
import egress  # noqa: E402


class EgressTest(unittest.TestCase):
    def test_loopback(self):
        output = StringIO()
        with redirect_stdout(output):
            egress.main()
        self.assertIn("0 connections, 0 requests, 0 body bytes", output.getvalue())
        self.assertIn('"ticket [ID]"', output.getvalue())

    def test_no_connection_even_after_late_failure(self):
        with patch.object(egress, "HTTPConnection") as client:
            for action in ("mask", "block"):
                for body in (b'{}', b'{"note":42}', br'{"note":"a","n\u006fte":"b"}',
                             b'{"note":"DEMO-123456"}' + b' ' * 65536 + b'!',
                             b'{"note":"' + b'x' * egress.LIMIT + b'"}'):
                    with self.subTest(action=action, size=len(body)), self.assertRaises((ValueError, OSError)):
                        egress.post((), body, action=action)
            with self.assertRaises(ValueError):
                egress.post((), b'{"note":"public"}', action="allow")
            with self.assertRaises(PermissionError):
                egress.post((), b'{"note":"' + b'x' * 65536 + b'DEMO-123456"}', action="block")
            client.assert_not_called()

    def test_only_the_selected_field_changes(self):
        body = br'{"note":"DEMO-123456","outside":"DEMO-123456"}'
        self.assertEqual(egress.prepare(body, action="mask"),
                         br'{"note":"[ID]","outside":"DEMO-123456"}')
        clean = br'{"note":"DEMO-1234567","price":1.00}'
        self.assertEqual(egress.prepare(clean, action="block"), clean)


if __name__ == "__main__":
    unittest.main()
