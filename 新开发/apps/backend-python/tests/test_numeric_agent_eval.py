import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import unittest


FIXTURES = Path(__file__).parent / "fixtures" / "numeric_agent_eval"
REAL_INPUT_ENVS = ("NUMERIC_AGENT_EVAL_PDF_DIR", "NUMERIC_AGENT_EVAL_LAYOUT_DIR")


def load_json(path):
    return json.loads(Path(path).read_bytes())


def load_cases(group):
    return load_json(FIXTURES / f"{group}.json")


def bind_inputs(case, *, input_roots=None):
    """Validate and return the original PDF and layout paths for this case."""
    source = case["input"]
    if input_roots is not None:
        pdf_root, layout_root = input_roots
    elif case["group"] == "real":
        if not all(os.environ.get(name) for name in REAL_INPUT_ENVS):
            raise ValueError(f"Set both {' and '.join(REAL_INPUT_ENVS)} to run the real cases")
        pdf_root, layout_root = (Path(os.environ[name]) for name in REAL_INPUT_ENVS)
    else:
        pdf_root = layout_root = FIXTURES
    pdf = pdf_root / source["pdf"]
    layout = layout_root / source["layout"]
    for path, digest in ((pdf, source["pdf_sha256"]), (layout, source["layout_sha256"])):
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise ValueError(f"{case['case_id']}: SHA-256 mismatch for {path}")
    document = load_json(layout)
    if document["schema"] != "mapping-input-v1" or document["source_sha256"] != source["pdf_sha256"]:
        raise ValueError(f"{case['case_id']}: layout points at a different source")
    if len(document["pages"]) != source["page_count"]:
        raise ValueError(f"{case['case_id']}: unexpected layout page count")
    return pdf, layout


def source_key(source):
    return tuple(source[field] for field in ("page", "table_id", "row", "column"))


def same_value(expected, actual):
    if expected is None or isinstance(actual, bool):
        return expected is None and actual is None
    try:
        number = Decimal(str(actual))
        return number.is_finite() and Decimal(expected) == number
    except InvalidOperation:
        return False


def covers_pdf_region(region, references):
    x0, top, x1, bottom = region["bbox"]
    left, upper, right, lower = region["within"]
    for reference in references:
        if reference.get("page") != region["page"] or len(reference.get("bbox", [])) != 4:
            continue
        x, y, end_x, end_y = reference["bbox"]
        if (left <= x <= x0 <= x1 <= end_x <= right
                and upper <= y <= top <= bottom <= end_y <= lower):
            return True
    return False


def revision_matches(truth, row, actual):
    requirement = truth["revision"]
    revision_id = row.get("layout_revision")
    base = actual.get("base_layout_version")
    if not revision_id or not base or revision_id == base:
        return False
    revision = actual.get("revisions", {}).get(revision_id, {})
    return (revision.get("base_layout_version") == base
            and truth["source"]["table_id"] in revision.get("table_ids", [])
            and covers_pdf_region(requirement, revision.get("pdf_regions", [])))


def differing_fields(truth, row, actual):
    fields = [
        field for field in ("conditions", "measure", "status", "raw")
        if field not in row or truth[field] != row[field]
    ]
    if "value" not in row or not same_value(truth["value"], row["value"]):
        fields.append("value")
    if "candidates" in truth and sorted(row.get("candidates", [])) != sorted(truth["candidates"]):
        fields.append("candidates")
    if "pdf_region" in truth and not covers_pdf_region(truth["pdf_region"], row.get("pdf_regions", [])):
        fields.append("pdf_region")
    if "revision" in truth and not revision_matches(truth, row, actual):
        fields.append("revision")
    return fields


def score_case(case, actual):
    """Score the audited locations and segmentation checks in one replay."""
    expected = case["expected"]
    by_source = defaultdict(list)
    from baoxian_api.agent_runtime.numeric_table_model import iter_observations
    # Audited replay rows are an evaluation protocol, not a persisted numeric table.
    # A schema-bearing payload always goes through the native table contract.
    rows = iter_observations(actual) if 'schema' in actual else actual['observations']
    for row in rows:
        by_source[source_key(row["source"])].append(row)

    checks = []
    if actual.get("source_sha256") != expected["source_sha256"]:
        checks.append({"outcome": "incorrect", "fields": ["source_sha256"]})
    unique_rows = {key: rows[0] for key, rows in by_source.items() if len(rows) == 1}
    for truth in expected["observations"]:
        source = truth["source"]
        rows = by_source.pop(source_key(source), [])
        if not rows:
            checks.append({"source": source, "outcome": "missing"})
            continue
        if len(rows) != 1:
            checks.append({"source": source, "outcome": "duplicate", "count": len(rows)})
            continue
        row = rows[0]
        fields = differing_fields(truth, row, actual)
        if not fields:
            outcome = "matched_unresolved" if truth["status"] == "unresolved" else "matched"
        elif row.get("status") == "unresolved":
            outcome = "deferred" if truth["status"] != "unresolved" else "incorrect"
        else:
            outcome = "false_confirmation" if truth["status"] == "unresolved" else "incorrect"
        checks.append({"source": source, "outcome": outcome, "fields": fields})

    for rows in by_source.values():
        for row in rows:
            checks.append({"source": row["source"], "outcome": "unexpected"})

    for rule in expected.get("segments", []):
        left = unique_rows.get(source_key(rule["left"]), {}).get("segment")
        right = unique_rows.get(source_key(rule["right"]), {}).get("segment")
        matched = left and right and (left == right) == rule["same"]
        checks.append({
            "segment": rule,
            "outcome": "matched" if matched else "incorrect",
            "fields": [] if matched else ["segment"],
        })

    counts = Counter(check["outcome"] for check in checks)
    return {
        "case_id": case["case_id"], "counts": dict(counts), "checks": checks,
        "score": (counts["matched"] + counts["matched_unresolved"]) / len(checks),
    }


def score_group(group, actual_by_case, case_id=None, *, input_roots=None):
    """An empty input_roots tuple explicitly scores replay records without original input binding."""
    cases = [case for case in load_cases(group) if case_id in (None, case["case_id"])]
    if not cases:
        raise ValueError(f"Unknown {group} case: {case_id}")
    missing = {case["case_id"] for case in cases} - actual_by_case.keys()
    if missing:
        raise ValueError(f"No replay for {', '.join(sorted(missing))}")
    scores = []
    totals = Counter()
    for case in cases:
        if input_roots != ():
            bind_inputs(case, input_roots=input_roots)
        score = score_case(case, actual_by_case[case["case_id"]])
        scores.append(score)
        totals.update(score["counts"])
    return {
        "group": group, "cases": scores, "counts": dict(totals),
        "score": (totals["matched"] + totals["matched_unresolved"]) / totals.total(),
    }


def assert_fixture_anchors(test, case):
    _, layout = bind_inputs(case)
    tables = {table["table_id"]: table for table in load_json(layout)["tables"]}
    for point in case["expected"]["observations"]:
        page, table_id, row, col = source_key(point["source"])
        table = tables[table_id]
        test.assertEqual(table["page"], page, point["source"])
        cell = table["grid"][row][col]
        if point.get("base_omission") or point["status"] == "missing":
            test.assertIsNone(cell, point["source"])
        else:
            test.assertEqual(cell[0], point["raw"], point["source"])


class NumericAgentScoringTests(unittest.TestCase):
    def test_valid_grid_reference_does_not_excuse_wrong_conditions(self):
        point = {
            "source": {"table_id": "left", "page": 2, "row": 2, "column": 18},
            "conditions": {"sex": "male"},
            "measure": {"quantity": "cash_value", "denominator": "annual_premium", "basis": 1000, "unit": "CNY"},
            "status": "value", "raw": "591", "value": "591",
        }
        expected = {"source_sha256": "source-hash", "observations": [point]}
        case = {"case_id": "gender", "expected": expected}
        actual = deepcopy(expected)
        actual["observations"][0]["conditions"]["sex"] = "female"

        score = score_case(case, actual)

        self.assertEqual(score["score"], 0)
        self.assertEqual(score["counts"], {"incorrect": 1})
        self.assertEqual(score["checks"][0]["fields"], ["conditions"])

    def test_controlled_replay_matches_audited_anchors(self):
        for case in load_cases("controlled"):
            with self.subTest(case=case["case_id"]):
                assert_fixture_anchors(self, case)
        report = score_group("controlled", load_json(FIXTURES / "controlled-replay.json"))
        self.assertEqual(report["counts"], {"matched": 10, "matched_unresolved": 1})
        self.assertEqual(report["score"], 1)

    def test_controlled_replay_penalizes_context_values_and_evidence(self):
        tests = [
            ("controlled-continuation", 1, {"status": "value", "value": 0}, "incorrect", "status"),
            ("controlled-continuation", 2, {"segment": "page-2"}, "incorrect", "segment"),
            ("controlled-continuation", 2, {"measure": {
                "quantity": "cash_value", "denominator": "annual_premium", "basis": 1000, "unit": "CNY",
            }}, "incorrect", "measure"),
            ("controlled-continuation", 4, {"layout_revision": "unknown"}, "incorrect", "revision"),
            ("controlled-continuation", 5, {"status": "blank", "raw": ""}, "incorrect", "status"),
            ("controlled-enumeration", 1, {"status": "value", "value": 7721}, "false_confirmation", "status"),
            ("controlled-enumeration", 1, {"candidates": ["female"]}, "incorrect", "candidates"),
            ("controlled-enumeration", 1, {"pdf_regions": [{"page": 2, "bbox": [30, 32, 240, 60]}]},
             "incorrect", "pdf_region"),
            ("controlled-enumeration", 0, {"status": "unresolved", "value": None}, "deferred", "status"),
        ]
        cases = {case["case_id"]: case for case in load_cases("controlled")}
        good = load_json(FIXTURES / "controlled-replay.json")
        for case_id, index, change, outcome, field in tests:
            with self.subTest(case=case_id, change=change):
                actual = deepcopy(good[case_id])
                actual["observations"][index].update(change)
                score = score_case(cases[case_id], actual)
                self.assertLess(score["score"], 1)
                self.assertTrue(any(
                    check["outcome"] == outcome and field in check.get("fields", [])
                    for check in score["checks"]
                ), score)

    def test_replay_penalizes_repeat_header_duplicate_missing_and_wrong_document(self):
        case = load_cases("controlled")[0]
        actual = load_json(FIXTURES / "controlled-replay.json")[case["case_id"]]
        observations = actual["observations"]
        observations.append(deepcopy(observations[0]))
        observations.pop(1)
        repeated_header = deepcopy(observations[3])
        repeated_header["source"]["row"] = 0
        observations.append(repeated_header)
        actual["source_sha256"] = "wrong document"
        score = score_case(case, actual)
        self.assertEqual(score["counts"], {
            "incorrect": 2, "duplicate": 1, "missing": 1, "matched": 5, "unexpected": 1,
        })
        self.assertEqual(score["score"], 0.5)

    def test_real_input_binding_and_replay(self):
        if not any(os.environ.get(name) for name in REAL_INPUT_ENVS):
            self.skipTest("Set both real input directories to verify the original PDFs and layouts")
        for case in load_cases("real"):
            with self.subTest(case=case["case_id"]):
                assert_fixture_anchors(self, case)
        report = score_group("real", load_json(FIXTURES / "real-replay.json"))
        self.assertEqual(report["counts"], {"matched": 19})
        self.assertEqual(report["score"], 1)

    def test_real_replay_rejects_weak_evidence_and_wrong_business_interpretations(self):
        cases = {case["case_id"]: case for case in load_cases("real")}
        good = load_json(FIXTURES / "real-replay.json")
        gender = good["378-p2-side-by-side"]
        gender["observations"][0]["conditions"]["sex"] = "female"
        gender["revisions"]["scripted-revision"]["pdf_regions"][0]["bbox"] = [990, 481, 1210, 493]
        terms = good["378-p17-p18-term-change"]
        terms["observations"][2]["segment"] = terms["observations"][0]["segment"]
        terms["observations"][2]["conditions"]["coverage_years"] = 25
        reverse = good["381-p1-reverse-rate"]
        reverse["observations"][0]["measure"].update(quantity="annual_premium", denominator="sum_assured")
        per_hundred = good["341-p1-p2-per-hundred"]
        per_hundred["observations"][0]["measure"]["basis"] = 1000
        for case_id, fields in [
            ("378-p2-side-by-side", {"conditions", "revision"}),
            ("378-p17-p18-term-change", {"conditions", "segment"}),
            ("381-p1-reverse-rate", {"measure"}),
            ("341-p1-p2-per-hundred", {"measure"}),
        ]:
            with self.subTest(case=case_id):
                score = score_case(cases[case_id], good[case_id])
                self.assertLess(score["score"], 1)
                self.assertEqual(
                    {field for check in score["checks"] for field in check.get("fields", [])},
                    fields,
                )


def main():
    parser = argparse.ArgumentParser(description="Score an offline numeric Agent result replay")
    parser.add_argument("--group", choices=("controlled", "real"), default="controlled")
    parser.add_argument("--case")
    parser.add_argument("--actual", type=Path, help="JSON mapping of case IDs to normalized outputs")
    args = parser.parse_args()
    report = score_group(
        args.group, load_json(args.actual or FIXTURES / f"{args.group}-replay.json"), args.case,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["score"] == 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
