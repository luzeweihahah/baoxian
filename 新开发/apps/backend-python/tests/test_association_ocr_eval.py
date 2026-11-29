import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND.parents[1] / "scripts" / "association-ocr-eval.py"
FIXTURES = BACKEND / "tests" / "fixtures" / "association_ocr_eval"


class AssociationOcrEvalTests(unittest.TestCase):
    def run_score(self, *runs):
        command = [sys.executable, "-X", "utf8", str(SCRIPT), "score", "--split", "all"]
        with tempfile.TemporaryDirectory() as directory:
            for index, run in enumerate(runs):
                path = Path(directory) / f"{index}.json"
                path.write_text(json.dumps(run), encoding="utf-8")
                command.extend(["--run", str(path)])
            return subprocess.run(command, capture_output=True, encoding="utf-8")

    def load_replay(self):
        return json.loads((FIXTURES / "controlled-replay.json").read_text(encoding="utf-8"))

    def test_measurement_counts_ocr_boxes_without_grid_as_business_failure(self):
        from measure_numeric_pdf_ocr import EVAL, measure

        manifest_path = FIXTURES / "manifest.json"
        manifest = EVAL["load_manifest"](manifest_path)
        source = next(doc for doc in manifest["source_documents"] if doc["document_id"] == "enumerated-rate")
        entry = next(page for page in manifest["pages"] if page["document_id"] == source["document_id"])

        def parse(_body, _doc, _kind, digest):
            from baoxian_api.numeric_pdf import raster_numeric
            from types import SimpleNamespace

            raster_numeric.recognize_page(None, SimpleNamespace(page_number=1))
            return {
                "schema": "mapping-input-v1", "source_sha256": digest, "status": "failed", "tables": [],
                "pages": [{"page": 1, "width": 320, "height": 190, "status": "needs_review",
                           "review_reasons": ["ocr_grid_missing"],
                           "ocr": {"status": "completed", "original_detected_count": 1, "blocks": [
                               {"raw_text": "123", "native_bounding_box": [20, 30, 50, 70]},
                           ]}}],
            }

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            EVAL, {"load_manifest": lambda _: {"pages": [entry], "source_documents": [source]},
                   "verify_images": lambda *_: None}
        ), patch("measure_numeric_pdf_ocr._parse_numeric_layout", side_effect=parse), patch(
            "measure_numeric_pdf_ocr.recognize_page"
        ):
            run = measure(manifest_path, FIXTURES, Path(directory))

        page = run["pages"][0]
        self.assertEqual(page["status"], "business_failed")
        self.assertEqual(page["ocr_box_count"], 1)
        self.assertEqual(page["error"], "ocr_grid_missing")
        self.assertNotIn("result", page)
        result = self.run_score(run)
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)["runs"][0]["summary"]
        self.assertEqual(summary["page_status"]["business_failed"], 1)
        self.assertEqual(summary["ocr_status"]["boxes_detected"], 1)
        self.assertEqual(summary["performance"]["cold"]["samples"], 1)
        self.assertEqual(summary["numeric"]["expected_values"], 52)
        self.assertEqual(summary["numeric"]["detected_values"], 0)

    def test_replay_counts_exact_values_across_missing_and_failed_pages(self):
        result = self.run_score(self.load_replay())
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)["runs"][0]
        self.assertEqual(report["summary"]["page_status"], {
            "ok": 4, "missing_record": 10,
        })
        controlled = report["groups"]["controlled"]["numeric"]
        self.assertEqual(controlled["exact_rate"], 1)
        self.assertEqual(controlled["coverage"], 1)
        self.assertEqual(report["groups"]["controlled"]["structure"]["accuracy"], 1)

        degraded = self.load_replay()
        degraded["pages"][0]["status"] = "error"
        degraded["pages"][0]["error"] = "injected decode failure"
        del degraded["pages"][0]["result"]
        degraded["pages"].pop(1)
        result = self.run_score(degraded)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)["runs"][0]
        summary = report["summary"]
        self.assertEqual(summary["page_status"], {"ok": 2, "error": 1, "missing_record": 11})
        self.assertLess(summary["numeric"]["coverage"], 1)
        self.assertEqual(summary["numeric"]["expected_values"],
                         report["groups"]["controlled"]["numeric"]["expected_values"]
                         + report["groups"]["retained"]["numeric"]["expected_values"])
        self.assertLess(summary["structure"]["accuracy"], 1)

    def test_input_binding_and_common_denominators(self):
        replay = self.load_replay()
        alternate = copy.deepcopy(replay)
        alternate["run_id"] = "unavailable-engine"
        alternate["track"] = "engine"
        for page in alternate["pages"]:
            page["status"] = "engine_unavailable"
            page["error"] = "injected model unavailable"
            del page["result"]
        result = self.run_score(replay, alternate)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = json.loads(result.stdout)["runs"]
        self.assertEqual(first["summary"]["numeric"]["expected_values"],
                         second["summary"]["numeric"]["expected_values"])
        self.assertEqual(second["summary"]["page_status"]["engine_unavailable"], 4)
        self.assertEqual(second["summary"]["numeric"]["coverage"], 0)
        replay["pages"][0]["image_sha256"] = "0" * 64
        result = self.run_score(replay)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image_sha256", result.stderr)

    def test_injected_text_numeric_and_structure_errors(self):
        replay = self.load_replay()
        first = replay["pages"][0]["result"]
        first["text_blocks"][0]["text"] += "X"
        first["tables"][0]["merges"] = [[1, 0, 1, 2]]
        first["tables"][0]["headers"][0][0] = "Incorrect"
        first["cells"][0]["column"] += 1
        first["cells"][1]["raw"] = "-3"
        first["cells"][2]["raw"] = "75425"
        first["cells"][3]["raw"] += " CNY"
        first["cells"].append(copy.deepcopy(first["cells"][4]))
        replay["pages"][1]["result"]["cells"][3]["raw"] = "0"
        replay["pages"][2]["result"]["tables"][0]["continuation_of"] = None
        result = self.run_score(replay)
        self.assertEqual(result.returncode, 0, result.stderr)
        controlled = json.loads(result.stdout)["runs"][0]["groups"]["controlled"]
        self.assertEqual(controlled["text"]["edits"], 1)
        numeric = controlled["numeric"]
        self.assertEqual(numeric["expected_values"] - numeric["detected_values"], 1)
        self.assertEqual(numeric["detected_values"] - numeric["exact_values"], 4)
        self.assertEqual(numeric["extra_values"], 3)
        self.assertLess(numeric["precision_with_extras"], numeric["exact_rate"])
        self.assertEqual(numeric["expected_nonvalues"] - numeric["exact_nonvalues"], 1)
        structure = controlled["structure"]
        self.assertEqual(structure["expected_checks"] - structure["passed"], 3)

    def test_engine_replay_and_cold_warm_timing_are_reported_separately(self):
        replay = json.loads((FIXTURES / "engine-replay.json").read_text(encoding="utf-8"))
        for index, page in enumerate(replay["pages"], 1):
            page.update(phase="cold" if index == 1 else "warm", elapsed_ms=index,
                        peak_rss_bytes=1024 * index)
        result = self.run_score(self.load_replay(), replay)
        self.assertEqual(result.returncode, 0, result.stderr)
        engine = json.loads(result.stdout)["runs"][1]
        controlled = engine["groups"]["controlled"]
        self.assertEqual(engine["track"], "engine")
        self.assertEqual(controlled["text"]["cer"], 0)
        self.assertEqual(controlled["numeric"]["coverage"], 1)
        self.assertEqual(controlled["numeric"]["exact_rate"], 1)
        self.assertEqual(controlled["numeric"]["nonvalue_accuracy"], 1)
        self.assertEqual(controlled["structure"]["accuracy"], 0)
        self.assertEqual(controlled["performance"], {
            "cold": {"samples": 1, "p50_ms": 1, "p95_ms": 1},
            "warm": {"samples": 3, "p50_ms": 3, "p95_ms": 4},
            "peak_rss_bytes": 4096, "rss_samples": 4,
        })


if __name__ == "__main__":
    unittest.main()
