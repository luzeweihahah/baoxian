import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from baoxian_api.evals.models import CaseStatus
from baoxian_api.evals.runner import EvalRunner, SuiteRegistry
from baoxian_api.evals.suites import l2_formula
from baoxian_api.evals.suites.l2_formula import FrozenClause, score_draft


FIXTURES = Path(__file__).parent / "fixtures" / "evals" / "l2_formula"


def read(path):
    return json.loads(path.read_bytes())


def controlled():
    fixture = read(FIXTURES / "counterexamples.json")
    original = b"controlled original"
    fixture["layout"]["source_sha256"] = sha256(original).hexdigest()
    layout = json.dumps(fixture["layout"]).encode()
    snapshot = {
        "product_id": 7, "document_id": 9, "source": "controlled",
        "document_version_id": "test-version", "layout_version": "document-content-v1",
        "source_sha256": sha256(original).hexdigest(), "layout_sha256": sha256(layout).hexdigest(),
    }
    clause = FrozenClause(snapshot, original, layout)
    ref = {key: snapshot[key] for key in ("document_id", "source_sha256", "layout_sha256", "layout_version")}
    draft = deepcopy(fixture["draft"])
    draft["reading_scope"]["9"].update(ref)
    for formula in draft["formulas"]:
        for evidence in formula["evidence"]:
            evidence.update(ref)
    for coverage in draft["coverage"]:
        for evidence in coverage["references"]:
            evidence.update(ref)
    return clause, draft, fixture


class DraftTests(unittest.TestCase):
    def test_independent_counterexamples(self):
        clause, draft, fixture = controlled()
        self.assertEqual(score_draft(clause, draft, fixture["gold"]).status, CaseStatus.PASSED)
        for case in fixture["cases"]:
            with self.subTest(case=case["id"]):
                candidate = deepcopy(draft)
                for change in case.get("changes", [case]):
                    target = candidate
                    for key in change["path"][:-1]:
                        target = target[key]
                    key = change["path"][-1]
                    if change.get("remove"):
                        del target[key]
                    else:
                        target[key] = change["value"]
                result = score_draft(clause, candidate, fixture["gold"])
                self.assertEqual(result.status, CaseStatus.FAILED)
                self.assertLessEqual(set(case.get("codes", [case.get("code")])),
                                     {row["code"] for row in result.trace["findings"]})

    def test_rejects_tampered_frozen_bytes_even_with_unmodified_draft(self):
        clause, draft, fixture = controlled()
        for original, layout in ((clause.original + b" ", clause.layout), (clause.original, clause.layout + b" ")):
            with self.subTest(original_tampered=original != clause.original):
                result = score_draft(FrozenClause(clause.identity, original, layout), draft, fixture["gold"])
                self.assertEqual(result.status, CaseStatus.FAILED)
                self.assertEqual(result.trace["findings"][0]["code"], "snapshot_mismatch")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def saved_run(root, clause, draft, *, segmented=True, conflict=False, truncate=False, projections=None):
    root.mkdir()
    manifest = {
        "schema": "l2-clause-manifest-v1", "status": "ready",
        "identity": dict(clause.identity), "original": "clause.pdf", "layout": "layout.json",
        "planned_pages": draft["reading_scope"][str(clause.identity["document_id"])]["pages"], "segments": [],
    }
    (root / "clause.pdf").write_bytes(clause.original)
    (root / "layout.json").write_bytes(clause.layout)
    planned = manifest["planned_pages"]
    runs = projections or [(pages, deepcopy(draft)) for pages in
                           (([1], [2]) if segmented else (planned,))]
    for index, (pages, projection) in enumerate(runs):
        segment = {"segment_id": f"s{index}", "planned_pages": pages, "shared_definitions": [],
                   "continuation_refs": [], "selected_attempt_id": f"a{index}", "attempts": []}
        manifest["segments"].append(segment)
        if projections is None and segmented and not index:
            projection["reading_scope"]["9"]["pages"] = [1]
        if projections is None and index:
            segment["shared_definitions"] = [{"page": 1, "reference": {"block_id": "main"}}]
            segment["continuation_refs"] = [{"page": 1, "table_id": "refund"}]
            if conflict:
                projection["formulas"][0]["definition"]["expression"] = 999
        input_bytes = l2_formula.segment_input(clause, segment)
        output_bytes = encode(projection)
        attempt = {"attempt_id": f"a{index}", "input": f"input-{index}.json",
                   "output": f"output-{index}.json", "events": f"events-{index}.jsonl",
                   "input_sha256": sha256(input_bytes).hexdigest(), "output_sha256": sha256(output_bytes).hexdigest()}
        segment["attempts"].append(attempt)
        (root / attempt["input"]).write_bytes(input_bytes)
        (root / attempt["output"]).write_bytes(output_bytes)
        events = [
            {"type": "tool_result", "truncated": True},
            {"type": "model_payload", "direction": "input", "complete": not truncate, "attempt_id": f"a{index}",
             "sha256": attempt["input_sha256"]},
            {"type": "model_payload", "direction": "output", "complete": True, "attempt_id": f"a{index}",
             "sha256": attempt["output_sha256"]},
            {"type": "usage", "input_tokens": 23, "output_tokens": 7, "cached_tokens": 3, "cost": 0.02},
            {"type": "attempt_end", "status": "completed", "elapsed_seconds": 2.5, "attempt_id": f"a{index}"},
        ]
        (root / attempt["events"]).write_bytes(b"\n".join(encode(event) for event in events))
    path = root / "manifest.json"
    path.write_bytes(encode(manifest))
    return path


class ManifestTests(unittest.TestCase):
    def test_segmented_replay_matches_single_and_reports_cost(self):
        clause, draft, fixture = controlled()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            single = saved_run(root / "single", clause, draft, segmented=False)
            segmented = saved_run(root / "segmented", clause, draft)
            result = l2_formula.compare_replays(single, segmented, fixture["gold"])
            self.assertEqual(result.status, CaseStatus.PASSED)
            self.assertEqual(result.trace["segmented_usage"]["input_tokens"], 46)
            self.assertEqual(result.trace["segmented_usage"]["output_tokens"], 14)
            self.assertEqual(result.trace["segmented_usage"]["cached_tokens"], 6)
            self.assertEqual(result.trace["segmented_usage"]["elapsed_seconds"], 5)
            self.assertEqual(result.trace["segmented_usage"]["cost"], 0.04)
            self.assertEqual(result.trace["segmented_usage"]["log_crops"], 2)

    def test_conflict_goes_to_review_and_payload_truncation_fails(self):
        clause, draft, fixture = controlled()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            gold = deepcopy(fixture["gold"])
            gold["items"].append({"id": "pay", "result_key": "pay"})
            conflict = l2_formula.score_manifest(saved_run(root / "conflict", clause, draft, conflict=True), gold)
            self.assertEqual(conflict.status, CaseStatus.PENDING_REVIEW)
            self.assertNotIn("pay", conflict.trace["formulas"])
            self.assertEqual(len(conflict.trace["conflicts"]["pay"]), 2)
            self.assertIn("gold_result_unassessed", conflict.message)
            truncated = l2_formula.score_manifest(saved_run(root / "truncated", clause, draft, truncate=True))
            self.assertEqual(truncated.status, CaseStatus.FAILED)
            self.assertIn("model_payload_truncated", truncated.message)
            self.assertEqual(truncated.trace["page_delivery_status"], "partial")

    def test_tampered_segment_and_unverified_long_clause(self):
        clause, draft, _ = controlled()
        with TemporaryDirectory() as tmp:
            path = saved_run(Path(tmp) / "run", clause, draft)
            (path.parent / "output-0.json").write_bytes(b"{}")
            self.assertIn("segment_hash_mismatch", l2_formula.score_manifest(path).message)
        result = l2_formula.score_manifest(FIXTURES / "long-clause.pending.json")
        self.assertEqual(result.status, CaseStatus.PENDING_REVIEW)
        self.assertFalse(result.trace["long_clause_rollout"])

    def test_failed_attempt_can_be_recovered_without_ignoring_stale_selected_receipts(self):
        clause, draft, _ = controlled()
        with TemporaryDirectory() as tmp:
            path = saved_run(Path(tmp) / "run", clause, draft)
            manifest = read(path)
            segment = manifest["segments"][0]
            attempt = segment["attempts"][0] | {"attempt_id": "old", "events": "old.jsonl",
                                                "output": None, "output_sha256": None}
            segment["attempts"].insert(0, attempt)
            (path.parent / "old.jsonl").write_bytes(encode(
                {"type": "attempt_end", "attempt_id": "old", "status": "length", "elapsed_seconds": 1.5}
            ))
            path.write_bytes(encode(manifest))
            result = l2_formula.score_manifest(path)
            self.assertEqual(result.status, CaseStatus.PASSED)
            self.assertEqual(result.trace["usage"]["retries"], 1)
            self.assertEqual(result.trace["usage"]["model_payload_truncations"], 1)
            self.assertIn("model_payload_truncated", result.trace["attempts"]["old"]["findings"])
            event_file = path.parent / segment["attempts"][1]["events"]
            event_file.write_bytes(event_file.read_bytes().replace(b'"attempt_id":"a0"', b'"attempt_id":"old"', 2))
            self.assertIn("invalid_model_payload_receipt", l2_formula.score_manifest(path).message)


class GoldTests(unittest.TestCase):
    def test_originals_and_golden_drafts_through_registered_suite(self):
        registry = SuiteRegistry()
        l2_formula.register_l2_formula(registry, FIXTURES / "cases.json")
        with TemporaryDirectory() as tmp:
            result_dir = EvalRunner(registry, Path(tmp)).run(suite_ids=["l2_formula"], trace=True)
            cases = [json.loads(line) for line in (result_dir / "cases.jsonl").read_bytes().splitlines()]
            self.assertEqual({row["case_id"]: row["status"] for row in cases}, {
                "short-140": CaseStatus.PASSED, "short-384": CaseStatus.PENDING_REVIEW,
                "long-clause": CaseStatus.PENDING_REVIEW,
                "long-432-ci-34p": CaseStatus.FAILED, "long-171-ci-43p": CaseStatus.FAILED,
            })
            for row in cases[:2]:
                self.assertEqual(row["deterministic_metrics"]["gold_accuracy"], 1)
            rollout_expectations = {
                "long-432-ci-34p": (4 / 6, {"moderate_illness_benefit", "minor_death_benefit_limit"}),
                "long-171-ci-43p": (4 / 8, {"death_benefit", "cardiovascular_second_benefit",
                                          "senior_major_illness_extra_benefit", "waiting_period_days"}),
            }
            for row in cases:
                if row["case_id"] not in rollout_expectations:
                    continue
                accuracy, missing = rollout_expectations[row["case_id"]]
                trace = read(result_dir / row["trace_ref"])["trace"]
                self.assertEqual(row["deterministic_metrics"]["gold_accuracy"], accuracy)
                self.assertFalse(trace["long_clause_rollout"])
                self.assertEqual(trace["candidate_source"], "frozen_replay")
                self.assertEqual(trace["page_delivery_status"], "complete")
                self.assertEqual({item["location"] for item in trace["findings"]
                                  if item["code"] == "gold_result_missing"}, missing)
                self.assertIn("long_clause_body_segment_without_formula", row["message"])
                self.assertIn("long_clause_cross_segment_structure_missing", row["message"])

    def test_long_clause_placeholder_segments_cannot_pass_even_with_the_original_narrow_gold(self):
        for number in (432, 171):
            with self.subTest(number=number):
                root = FIXTURES / f"long-{number}"
                manifest = root / "segmented" / "manifest.json"
                gold = read(root / "gold.json")
                gold["items"] = gold["items"][:4]
                result = l2_formula.score_manifest(manifest, gold)
                self.assertEqual(result.deterministic_metrics["gold_accuracy"], 1)
                self.assertEqual(result.status, CaseStatus.PENDING_REVIEW)
                self.assertFalse(result.trace["long_clause_rollout"])
                self.assertIn("long_clause_body_segment_without_formula", result.message)

    def test_384_rejects_deleted_refund_row_and_wrong_cash_value_timing(self):
        root = FIXTURES / "384"
        gold = read(root / "gold.json")
        clause = FrozenClause(gold["identity"], (root / "clause.pdf").read_bytes(),
                              (root / "layout.json").read_bytes())
        draft = read(root / "draft.json")
        formulas = {formula["definition"]["result_key"]: formula for formula in draft["formulas"]}
        formulas["exclusion_cash_value_refund"]["evidence"] = [
            item for item in formulas["exclusion_cash_value_refund"]["evidence"]
            if item["reference"].get("row") != 2
        ]
        formulas["suspension_termination_refund"]["definition"]["expression"]["as_of"] = "termination"
        result = score_draft(clause, draft, gold)
        self.assertEqual(result.status, CaseStatus.FAILED)
        self.assertIn("gold_table_row_missing", result.message)
        self.assertIn("gold_value_mismatch", result.message)

    def test_384_rejects_footnote_as_exponent_and_unsupported_minor_limit(self):
        root = FIXTURES / "384"
        gold = read(root / "gold.json")
        clause = FrozenClause(gold["identity"], (root / "clause.pdf").read_bytes(),
                              (root / "layout.json").read_bytes())
        draft = read(root / "draft.json")
        death = next(formula for formula in draft["formulas"] if formula["definition"]["result_key"] == "death_benefit")
        death["definition"]["expression"]["exponent"] = 5
        death["review_status"] = "supported"
        result = score_draft(clause, draft, gold)
        self.assertIn("gold_expression_mismatch", result.message)
        self.assertIn("supported_with_gaps", result.message)

    def test_140_original_replays_identically_across_a_dependency_between_segments(self):
        root = FIXTURES / "140"
        gold = read(root / "gold.json")
        clause = FrozenClause(gold["identity"], (root / "clause.pdf").read_bytes(),
                              (root / "layout.json").read_bytes())
        draft = read(root / "draft.json")
        projections = []
        for pages in (list(range(1, 5)), list(range(5, 10))):
            projection = deepcopy(draft)
            projection["reading_scope"][str(clause.identity["document_id"])]["pages"] = pages
            projection["formulas"] = [formula for formula in draft["formulas"]
                                      if formula["source_position"]["page"] in pages]
            projection["coverage"] = [claim for claim in draft["coverage"]
                                      if claim["references"][0]["page"] in pages]
            projections.append((pages, projection))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            single = saved_run(root / "single", clause, draft, segmented=False)
            segmented = saved_run(root / "segmented", clause, draft, projections=projections)
            result = l2_formula.compare_replays(single, segmented, gold)
            self.assertEqual(result.status, CaseStatus.PASSED, result.message)
