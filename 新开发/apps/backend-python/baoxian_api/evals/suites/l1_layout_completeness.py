"""Run layout/identity regressions and score retained company coverage snapshots."""

import asyncio
from collections import Counter
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from ..models import CaseStatus, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, SideEffectDeclaration
from . import FIXTURES, READ_MODES


LAYOUT_PDF = FIXTURES / "numeric_agent_eval" / "enumerated-rate.pdf"
DEFAULT_SNAPSHOT = FIXTURES / "eval_l1_l2" / "completeness.json"
MATERIALS = ("clause", "prospectus", "rate_table", "cash_value_table")
STATUSES = (
    "available", "not_disclosed", "not_found", "missing_version", "download_failed",
    "parse_failed", "pending_review", "not_applicable",
)


def _material_status(attachment):
    originals = attachment.get("originals", ())
    if any(original["status"] == "current" for original in originals):
        return "available"
    official = attachment.get("officialResult", {}).get("status")
    disclosed = attachment.get("associationDisclosure", {}).get("status")
    if official == "download_failed":
        return "download_failed"
    if originals or official == "downloaded":
        return "missing_version"
    if official == "not_provided" or disclosed == "not_disclosed" and official in (None, "not_run"):
        return "not_disclosed"
    if official in ("not_found", "disclosed_not_found"):
        return "not_found"
    return "pending_review"


def _material_summary(slots):
    counts = Counter(slot["status"] for slot in slots)
    denominator = counts.total() - counts["not_applicable"]
    numerator = counts["available"]
    return {
        "numerator": numerator, "denominator": denominator,
        "score": numerator / denominator if denominator else None,
        "statuses": {status: counts[status] for status in STATUSES},
    }


def _product_slots(archive, assessments):
    # Archive IDs denote local product versions; names and document hashes can repeat.
    versions = {}
    for series in archive["series"]:
        for version in series["versions"]:
            product_id = version["product_id"]
            if versions.setdefault(product_id, version) != version:
                raise ValueError(f"Conflicting product version rows for product {product_id}")
    observations = {}
    for item in assessments:
        key = item["product_id"], item["category"]
        if (key[0] not in versions or key[1] not in MATERIALS or key in observations
                or item["status"] not in STATUSES or not item["evidence"]):
            raise ValueError(f"Invalid or duplicate material assessment: {key}")
        observations[key] = item

    slots = []
    for product_id, version in sorted(versions.items()):
        attachments = {item["type"]: item for item in version["attachments"]}
        for category in MATERIALS:
            attachment = attachments.get(category, {})
            assessment = observations.get((product_id, category))
            slots.append({
                "company_id": archive["company"]["id"], "product_id": product_id,
                "category": category, "status": assessment["status"] if assessment else _material_status(attachment),
                "attachment": attachment, "assessment": assessment,
            })
    identities = [{key: value for key, value in version.items() if key != "attachments"}
                  for version in versions.values()]
    return identities, slots


def _solvency_coverage(company_id, expected, scopes):
    if expected is not None and (len(set(expected)) != len(expected) or any(
        not re.fullmatch(r"\d{4}-Q[1-4]", period) for period in expected
    )):
        raise ValueError(f"Invalid or duplicate solvency quarter for company {company_id}")
    observed = {}
    for scope in scopes:
        period = scope["report_period"]
        if period:
            observed.setdefault(period, []).extend(scope["items"])
    rows = []
    for period in sorted(set(observed).union(expected or ())):
        items = observed.get(period, [])
        covered = any(item["status"] == "stored" and item["current"] for item in items)
        rows.append({"company_id": company_id, "report_period": period, "covered": covered,
                     "expected": None if expected is None else period in expected, "items": items})
    return rows


def score_completeness(snapshot):
    """Score the archived company universe and keep unmerged coverage evidence."""
    if (snapshot["schema"] != "data-completeness-snapshot-v1" or not snapshot["snapshot_id"]
            or snapshot["snapshot_kind"] not in ("controlled", "readonly_snapshot") or not snapshot["companies"]):
        raise ValueError("Expected a nonempty data-completeness-snapshot-v1")
    companies, slots, catalog, dividend, solvency, unmatched = [], [], [], [], [], []
    seen_ids = set()
    for company in snapshot["companies"]:
        archive, coverage = company["archive"], company["coverage"]
        company_id = archive["company"]["id"]
        if (company_id in seen_ids or coverage["company_id"] != company_id
                or any(coverage.get(key) is not None for key in (
                    "product_id", "series_name", "report_year", "report_period", "dividend_snapshot_id",
                ))):
            raise ValueError(f"Expected one unfiltered archive and coverage report for company {company_id}")
        seen_ids.add(company_id)
        identities, company_slots = _product_slots(archive, company.get("material_assessments", ()))
        slots.extend(company_slots)
        companies.append({
            "company": archive["company"], "versions": identities,
            "pending_attachments": archive.get("pending_attachments", []),
            "materials": _material_summary(company_slots),
        })
        for row in company.get("unmatched_official_versions", ()):
            if not row["source"]:
                raise ValueError("An unmatched official version requires a source reference")
            unmatched.append({**row, "company_id": company_id, "status": "pending_review"})
        scopes = coverage["scopes"]
        catalog.extend({**scope, "company_id": company_id} for scope in scopes
                       if scope["source"] == "official_catalog")
        dividend.extend({**scope, "company_id": company_id} for scope in scopes
                        if scope["category"] == "dividend")
        solvency.extend(_solvency_coverage(company_id, company.get("expected_solvency_periods"), (
            scope for scope in scopes if scope["source"] == "official_solvency_reports"
        )))

    # The scope can declare fiscal fields and periods independently of any product attachment.
    quarters_known = all(company.get("expected_solvency_periods") is not None for company in snapshot["companies"])
    declared = sum(row["expected"] is True for row in solvency) if quarters_known else None
    covered = sum(row["expected"] is True and row["covered"] for row in solvency)
    return {
        "schema": "data-completeness-report-v1", "snapshot_id": snapshot["snapshot_id"],
        "snapshot_kind": snapshot["snapshot_kind"], "company_count": len(companies), "companies": companies,
        "product_version_count": sum(len(company["versions"]) for company in companies),
        "materials": _material_summary(slots), "material_slots": slots,
        "by_category": {kind: _material_summary([slot for slot in slots if slot["category"] == kind])
                        for kind in MATERIALS},
        "catalog_scopes": catalog, "dividend_scopes": dividend,
        "solvency_coverage": {"declared_total": declared, "covered": covered,
                              "observed_covered": sum(row["covered"] for row in solvency),
                              "score": covered / declared if declared else None, "quarters": solvency},
        "unmatched_official_versions": unmatched,
    }


def _broken_xref():
    from ...numeric_pdf.compact_native import extract_mapping_input
    from ...numeric_pdf.models import ParseConfig

    source = LAYOUT_PDF.read_bytes()
    offset = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", source)
    broken = source[:offset.start(1)] + str(int(offset[1]) + 1).encode() + source[offset.end(1):]
    config = ParseConfig(extract_tables=True, ocr_mode="off")
    original = extract_mapping_input(source, "xref-probe", "premium_rate", config=config)
    repaired = extract_mapping_input(broken, "xref-probe", "premium_rate", config=config)
    grids = [table["grid"] for table in repaired["tables"]]
    reasons = repaired["pages"][0]["review_reasons"]
    return {
        "reviewable_recovery": repaired["status"] == "partial" and "pdf_xref_recovered" in reasons,
        "grid_preserved": bool(grids) and grids == [table["grid"] for table in original["tables"]],
    }


def _table_identity():
    from ...numeric_pdf import table_evidence
    from ...numeric_pdf.tables import make_table

    matrix = [1, 0, 0, 1, 0, 0]
    cells = [{"bbox": [x, y, x + 10, y + 10], "text": label}
             for x, y, label in ((0, 0, "a"), (10, 0, "b"), (0, 10, "c"))]
    tables = [make_table([0, 0, 20, 20], cells, 1, matrix, "key", rank, "ruled") for rank in (1, 2)]
    expected = [table["table_id"] for table in tables]

    class Page:
        page_number = 1
        chars = []

        def extract_words(self, **kwargs):
            return []

    with patch.object(table_evidence, "text_tolerances", return_value=(1, 1)), \
         patch.object(table_evidence, "extract_text", return_value="recovered"):
        recovered = table_evidence.capture(Page(), tables, matrix, "key")
    return {
        "original_table_ids_preserved": len(set(expected)) == 2
        and [table["table_id"] for table in recovered] == expected,
        "unique_cell_ids": len({cell["cell_id"] for table in recovered for cell in table["cells"]}) == 8,
        "one_cell_recovered_per_table": all(table["physical_recovery"]["cells_added"] == 1 for table in recovered),
    }


async def _parent_history_scope():
    from ...chinalife_adapter import ChinaLifeAdapter
    from ...official_catalog import CatalogReader
    from ...official_identity import resolve_catalog

    name = "当前保险"

    class Gateway:
        def __init__(self, parent_name, parent_filing):
            target = {"productname": name, "id": "target", "clause": "/upload/A.pdf"}
            parent = {"productname": parent_name, "id": "parent", "historyflag": "Y"}
            if parent_filing:
                parent["clause"] = f"/upload/{parent_filing}.pdf"
            self.rows = [target, parent]

        async def fetch_page(self, url):
            query = parse_qs(urlsplit(url).query)
            if "productName" in query:
                body = {"unavailable": True}
            else:
                rows = [] if query.get("type") == ["2"] else self.rows
                body = {"count": len(rows), "list": rows}
            return {"url": url, "html": json.dumps(body, ensure_ascii=False)}

    async def read_filing(url):
        code = url.rsplit("/", 1)[-1].removesuffix(".pdf")
        return {"status": "homepage_only", "normalized": code, "homepage": {"sha256": code * 64}}

    checks = {}
    for label, parent_name, parent_filing, product_filing, allowed in (
        ("unrelated_parent", "其他保险", "B", "A", True),
        ("same_name_parent", name, "B", "A", False),
        ("same_filing_parent", "其他保险", "A", "A", False),
        ("unknown_parent_filing", "其他保险", None, "A", False),
        ("unknown_target_filing", "其他保险", "B", None, False),
    ):
        product = {"id": 1, "name": name}
        if product_filing:
            product["filingEvidence"] = [{"filing": {"status": "verified", "normalized": product_filing}}]
        catalog = await CatalogReader(ChinaLifeAdapter(Gateway(parent_name, parent_filing))).walk()
        report = await resolve_catalog(catalog, [product], read_filing)
        failures = [(item["parentRef"]["row_key"], item["productIds"]) for item in report["pageFailures"]]
        target = next(item for item in report["candidates"] if item["downloadUrl"].endswith("/A.pdf"))
        checks[label] = (not report["coverageComplete"] and not report["notFoundProductIds"]
                         and failures == [("parent", [] if allowed else [1])]
                         and target["matchStatus"] == ("matched" if allowed else "ambiguous")
                         and target["matchEvidence"]["reason"] ==
                         ("exact_filing_match" if allowed else "incomplete_catalog"))
    return checks


def register(registry, *, snapshot=None):
    snapshot = DEFAULT_SNAPSHOT if snapshot is None else Path(snapshot).resolve()
    registry.register(
        EvalSuiteSpec("l1_layout_completeness", READ_MODES, (ModelMode.REPLAY,),
                      side_effects=SideEffectDeclaration(reads=("frozen PDF and company coverage snapshot",)),
                      tags=("l1",)),
        (
            EvalCase("broken_xref", tags=("layout",), input_files=(LAYOUT_PDF,)),
            EvalCase("table_identity", tags=("layout",)),
            EvalCase("parent_history_scope", tags=("catalog",)),
            EvalCase("data_completeness", tags=("completeness",), input_files=(snapshot,)),
        ),
        execute,
    )


def execute(case, context):
    if case.case_id == "data_completeness":
        report = score_completeness(json.loads(case.input_files[0].read_bytes()))
        score = report["materials"]["score"]
        return EvalResult(CaseStatus.PASSED if score is not None else CaseStatus.PENDING_REVIEW,
                          report["snapshot_kind"], trace=report,
                          deterministic_metrics={} if score is None else {"data_completeness_score": score})
    probes = {"broken_xref": _broken_xref, "table_identity": _table_identity,
              "parent_history_scope": lambda: asyncio.run(_parent_history_scope())}
    checks = probes[case.case_id]()
    failed = [name for name, passed in checks.items() if not passed]
    return EvalResult(CaseStatus.FAILED if failed else CaseStatus.PASSED,
                      ", ".join(failed), trace=checks)
