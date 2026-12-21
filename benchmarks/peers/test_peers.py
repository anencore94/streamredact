"""Acceptance tests for an operator comparing scanners before changing agent policy."""

import csv
import json
import math
import re
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import Mock, patch

import check
import corpus
import field_report
import fields
import run
import scan_api

RESULTS = Path(__file__).resolve().parents[1] / "results/peers"


class ComparisonTests(unittest.TestCase):
    def test_recorded_fields(self):
        with (RESULTS / "fields.jsonl").open() as source:
            report = field_report.summarize(json.loads(line) for line in source)
        self.assertEqual(len(report), 180)

    def test_optimized_field_comparison(self):
        with (RESULTS / "fields-optimized.jsonl").open() as source:
            report = field_report.summarize(json.loads(line) for line in source)
        rows = list(field_report.comparison(report))
        self.assertIn(("regex_set", 1024, "p50_us", 28, 2, 0), rows)
        self.assertIn(("regex_set", 1024, "p99_us", 23, 1, 6), rows)
        self.assertIn(("regex_set", None, "peak_rss_mib", 0, 0, 60), rows)
        self.assertIn(("siphon", None, "p50_us", 60, 0, 0), rows)

    def test_identifier_field_comparison(self):
        with (RESULTS / "fields-ids.jsonl").open() as source:
            report = field_report.summarize(json.loads(line) for line in source)
        rows = list(field_report.comparison(report))
        for peer in ("regex_set", "siphon"):
            self.assertIn((peer, None, "peak_rss_mib", 60, 0, 0), rows)
        self.assertIn(("regex_set", None, "p50_us", 58, 2, 0), rows)
        self.assertIn(("regex_set", 1024, "p99_us", 23, 1, 6), rows)

    def test_field_table_counts_ties_and_keeps_metric_direction(self):
        with (RESULTS / "fields.jsonl").open() as source:
            report = field_report.summarize(json.loads(line) for line in source)
        for row in report:
            row.update(dict.fromkeys(run.METRICS, 1))
            if row["engine"] == "stream" and row["bytes"] == 1024:
                row.update(p50_us=0.5, ops_s=2)
        rows = list(field_report.comparison(report))
        self.assertEqual(len(rows), 36)
        self.assertIn(("siphon", None, "p50_us", 30, 30, 0), rows)
        self.assertIn(("regex_set", 1024, "ops_s", 0, 0, 30), rows)
        self.assertIn(("regex_set", 1048576, "ops_s", 0, 30, 0), rows)
        for invalid in (report[:-1], report + report[:1]):
            with self.assertRaises(ValueError):
                field_report.markdown(invalid)

    def test_paired_comparisons(self):
        for tag in ("windows-v030", "windows-before", "ids-before"):
            remaining = set(product((1, 32, 128), (1024, 1 << 20), (1, 4),
                                    fields.WORKLOADS, range(5), ("baseline", "candidate")))
            with (RESULTS / f"{tag}.csv").open() as source:
                for row in csv.DictReader(source):
                    key = (int(row["rules"]), int(row["bytes"]), int(row["workers"]),
                           row["workload"], int(row["repeat"]), row["path"])
                    self.assertIn(key, remaining)
                    remaining.remove(key)
                    for name in run.METRICS:
                        self.assertTrue(math.isfinite(float(row[name])) and float(row[name]) >= 0)
                    self.assertLessEqual(float(row["p50_us"]), float(row["p95_us"]))
                    self.assertLessEqual(float(row["p95_us"]), float(row["p99_us"]))
            self.assertFalse(remaining)

    def test_gateway_fields(self):
        for rules in (1, 32, 128):
            pattern = re.compile("|".join(corpus.custom_rules(rules)), re.ASCII | re.IGNORECASE)
            for size in (1024, 1 << 20):
                for workload in fields.WORKLOADS:
                    text, matches = fields.payload(size, rules, workload)
                    self.assertEqual(len(text.encode()), size)
                    self.assertEqual(sum(1 for _ in pattern.finditer(text)), matches)

    def test_incomplete_gateway_reports(self):
        def native(engine, rules, **kwargs):
            if "cases" in kwargs:
                return [case.deny for case in fields.controls(rules)]
            return dict.fromkeys(run.METRICS, 1) | {"scans": 8}

        with (
            patch.object(run, "native", native),
            patch.object(run, "metadata", return_value={"corpus_sha256": corpus.fingerprint()}),
            patch.object(fields, "subprocess"),
        ):
            rows = list(fields.compare(smoke=True))
        summary = field_report.summarize(rows)
        self.assertEqual(len(summary), 30)
        with self.assertRaisesRegex(ValueError, "full matrix"):
            field_report.markdown(summary)
        with self.assertRaisesRegex(ValueError, "corpus"):
            field_report.summarize([rows[0] | {"corpus_sha256": "wrong"}, *rows[1:]])
        for invalid in ([], rows[:-1], rows + [rows[-1]], rows[:1] + rows[2:]):
            with self.assertRaises(ValueError):
                field_report.summarize(invalid)
        for changes in ({"scans": 0}, {"sha256": "other"}, {"p99_us": 0}, {"ops_s": float("nan")},
                        {"repeat": False}, {"workers": True}, {"p50_us": True}):
            with self.assertRaises(ValueError):
                field_report.summarize(rows[:-1] + [rows[-1] | changes])

    def test_policy_controls_and_dense_inputs(self):
        for n, count in ((1, 10), (32, 26), (128, 26)):
            pattern = re.compile("|".join(corpus.custom_rules(n)), re.I | re.ASCII)
            cases = list(corpus.custom(n))
            self.assertEqual(len(cases), count)
            for case in cases:
                self.assertEqual(bool(pattern.search(case.text)), case.deny, case.name)
            for size in (1024, 65536, 1048576):
                for late, dense in ((False, False), (True, False), (False, True)):
                    text = corpus.payload(size, n, late, dense=dense)
                    self.assertEqual(len(text.encode()), size)
                    hit = pattern.search(text)
                    self.assertEqual(bool(hit), late)
                    if late:
                        self.assertEqual(hit.end(), size)

    def test_coverage_counts_and_scoring(self):
        cases = list(corpus.coverage())
        self.assertEqual((len(cases), sum(c.deny for c in cases)), (56, 24))
        result = run.score(cases, [False] * len(cases))
        self.assertEqual((result["fn"], result["tn"], result["recall"]), (24, 32, 0))
        for invalid in ([], [False] * 55, [0] * 56):
            with self.assertRaises(ValueError):
                run.score(cases, invalid)
        with self.assertRaises(ValueError):
            run.score(cases[:1] * 2, [True, True])

    def test_isolated_sessions_and_early_denials(self):
        sessions = {}

        def inspect(data):
            doc = json.loads(data)
            key = doc["context"]["session_id"]
            sessions[key] = sessions.get(key, "") + doc["input"]["text"]
            return sessions[key] == "LAB000-123456"

        result = scan_api.split_score(inspect)
        self.assertEqual((len(sessions), result["tp"], result["tn"]), (28, 14, 14))
        self.assertEqual(result["early_denials"], [])
        wrong = scan_api.split_score(lambda _: True)
        self.assertEqual((len(wrong["early_denials"]), wrong["fp"]), (28, 14))

    def test_transport_errors_never_count_as_verdicts(self):
        for status, state, decision in ((429, "error", "deny"), (200, "error", "allow"),
                                        (200, "completed", "warn"), (200, "completed", None)):
            client = Mock()
            response = client.getresponse.return_value
            response.status = status
            response.read.return_value = json.dumps({"kind": "dlp", "status": state, "decision": decision})
            with self.assertRaises(RuntimeError):
                scan_api.verdict(client, "test", b"{}")

    def test_recorded_precision_matrix_and_controls(self):
        data = json.loads((RESULTS / "precision.json").read_text())
        self.assertFalse(data["smoke"])
        self.assertEqual(data["corpus_sha256"], corpus.fingerprint())
        self.assertEqual(data["coverage"]["luhn"]["tp"], 24)
        self.assertEqual(data["coverage"]["luhn"]["errors"], [])
        self.assertEqual(data["sessions"]["group_window"]["errors"], [])
        self.assertEqual(data["excerpts"]["by_category"]["renamed"]["combined"], 16)
        expected = {(n, size, workers, kind) for n in (32, 128) for size in (1024, 65536, 1048576)
                    for workers in (1, 8) for kind in ("clean", "near", "late")}
        for row in data["timing"]:
            key = row["rules"], row["bytes"], row["workers"], row["workload"]
            self.assertIn(key, expected)
            expected.remove(key)
            self.assertEqual(row["repeats"], 5)
            for arm in ("generic", "specialized"):
                self.assertTrue(all(row[arm][k] > 0 for k in run.METRICS))
                self.assertLessEqual(row[arm]["p50_us"], row[arm]["p95_us"])
        self.assertFalse(expected)

    def test_checked_in_reports_and_missing_measurement(self):
        native, http = [json.loads((RESULTS / f"{name}.json").read_text()) for name in ("native", "http")]
        self.assertFalse(native["smoke"])
        check.validate(native, http)
        for report in (native, http):
            report["coverage"]["stream"]["all"]["errors"].append("new-alarm")
        with self.assertRaisesRegex(ValueError, "coverage regression"):
            check.validate(native, http)
        for report in (native, http):
            report["coverage"]["stream"]["all"]["errors"].pop()
        http["timing"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete timing"):
            check.validate(native, http)


if __name__ == "__main__":
    unittest.main()
