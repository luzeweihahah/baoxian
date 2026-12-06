from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from baoxian_api.evals.isolation import IsolationError
from baoxian_api.evals.report import read_cases
from baoxian_api.evals.runner import EvalRunner, default_registry
from baoxian_api.evals.suites.l1_layout_completeness import score_completeness


COMPLETENESS_FIXTURE = Path(__file__).parent / "fixtures/eval_l1_l2/completeness.json"


class EvalL1L2NumericTests(unittest.TestCase):
    def run_suites(self, suites, **options):
        with tempfile.TemporaryDirectory() as output:
            run = EvalRunner(default_registry(), Path(output)).run(suite_ids=suites, trace=True, **options)
            return {row["case_id"]: (row, json.loads((run / row["trace_ref"]).read_bytes())["trace"])
                    for row in read_cases(run)}

    def test_ocr_replays_keep_original_report_and_page_denominators(self):
        rows = self.run_suites(["l1_ocr"])
        for split, pages in (("all", 14), ("holdout", 9), ("development", 5)):
            row, report = rows[split]
            self.assertEqual(row["status"], "passed")
            self.assertEqual(report["schema"], "association-ocr-report-v1")
            self.assertEqual(report["split"], split)
            self.assertEqual(report["source_unretained_pages"], 18)
            self.assertEqual([len(run["pages"]) for run in report["runs"]], [pages, pages])
        fixture = Path(__file__).parent / "fixtures/association_ocr_eval/example-summary.json"
        expected = json.loads(fixture.read_bytes())
        self.assertEqual(rows["all"][1]["runs"][0]["summary"], expected["runs"][0]["summary"])

    def test_numeric_group_replays_keep_correct_unresolved_and_original_denominator(self):
        with patch.dict("os.environ", {"NUMERIC_AGENT_EVAL_PDF_DIR": "", "NUMERIC_AGENT_EVAL_LAYOUT_DIR": ""}):
            rows = self.run_suites(["l2_numeric"], resource_mode="readonly_snapshot")
        row, report = rows["controlled"]
        self.assertEqual(row["status"], "passed")
        self.assertEqual(report["group"], "controlled")
        self.assertEqual(report["counts"]["matched_unresolved"], 1)
        self.assertEqual(sum(report["counts"].values()), 11)
        self.assertEqual(report["score"], 1)
        row, report = rows["real"]
        self.assertEqual(row["status"], "pending_review")
        self.assertEqual(report["counts"], {"matched": 19})
        self.assertEqual(report["input_binding"], "unverified")

    def test_layout_probes_and_frozen_completeness_run_without_service_configuration(self):
        rows = self.run_suites(["l1_layout_completeness"])
        for case_id in ("broken_xref", "table_identity", "parent_history_scope"):
            with self.subTest(case_id=case_id):
                self.assertEqual(rows[case_id][0]["status"], "passed", rows[case_id][1])
        _, report = rows["data_completeness"]
        self.assertEqual(report["snapshot_kind"], "controlled")
        self.assertEqual(report["company_count"], 1)
        self.assertEqual(report["product_version_count"], 2)
        self.assertEqual(report["materials"]["denominator"], 7)
        self.assertEqual(report["materials"]["numerator"], 1)
        self.assertEqual(report["materials"]["statuses"], {
            "available": 1, "not_disclosed": 1, "not_found": 1, "missing_version": 1,
            "download_failed": 1, "parse_failed": 1, "pending_review": 1, "not_applicable": 1,
        })
        self.assertEqual(report["catalog_scopes"][0]["declared_total"], 12)
        self.assertEqual(report["dividend_scopes"][0]["report_year"], 2025)
        self.assertIsNone(report["dividend_scopes"][0]["declared_total"])
        self.assertEqual(report["solvency_coverage"]["declared_total"], 2)
        self.assertEqual(report["solvency_coverage"]["covered"], 1)
        self.assertEqual(report["companies"][0]["versions"][1]["identity_status"], "pending_identity")
        unmatched, = report["unmatched_official_versions"]
        self.assertEqual(unmatched["status"], "pending_review")
        self.assertIn("url", unmatched["source"])
        with tempfile.TemporaryDirectory() as output, self.assertRaises(IsolationError):
            EvalRunner(default_registry(), Path(output)).run(
                suite_ids=["l1_ocr", "l1_layout_completeness", "l2_numeric"], resource_mode="isolated_write",
            )

    def test_cli_reads_and_fingerprints_an_explicit_completeness_snapshot(self):
        with tempfile.TemporaryDirectory() as output:
            output = Path(output)
            snapshot = output / "snapshot.json"
            data = json.loads(COMPLETENESS_FIXTURE.read_bytes())
            snapshot.write_text(json.dumps(data), encoding="utf-8")
            args = [
                sys.executable, "-X", "utf8", "-m", "baoxian_api.evals", "run",
                "--suite", "l1_layout_completeness", "--tag", "completeness",
                "--resource-mode", "readonly_snapshot", "--trace", "--output-dir", str(output / "runs"),
                "--completeness-snapshot", str(snapshot),
            ]
            result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            run = Path(result.stdout.strip())
            row, = read_cases(run)
            self.assertEqual(row["deterministic_metrics"], {"data_completeness_score": 1 / 7})
            data["snapshot_id"] = "another-capture"
            snapshot.write_text(json.dumps(data), encoding="utf-8")
            resume = subprocess.run(args + ["--resume", str(run)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(resume.returncode, 2, resume.stderr)
            self.assertIn("input fingerprint", resume.stderr)

    def test_completeness_deduplicates_archive_occurrences_and_leaves_unknown_quarters_unknown(self):
        data = json.loads(COMPLETENESS_FIXTURE.read_bytes())
        company, = data["companies"]
        series, = company["archive"]["series"]
        repeat = deepcopy(series["versions"][0])
        series["versions"].append(repeat)
        del company["expected_solvency_periods"]
        report = score_completeness(data)
        self.assertEqual(report["product_version_count"], 2)
        self.assertEqual(report["materials"]["denominator"], 7)
        self.assertIsNone(report["solvency_coverage"]["declared_total"])
        self.assertIsNone(report["solvency_coverage"]["score"])
        self.assertEqual(report["solvency_coverage"]["observed_covered"], 1)
        repeat["filing_number"] = "conflicting-filing"
        with self.assertRaisesRegex(ValueError, "Conflicting product version"):
            score_completeness(data)
