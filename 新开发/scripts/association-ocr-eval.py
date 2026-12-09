"""Replay association OCR page records without loading an engine or the application."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import unicodedata


FIXTURES = Path(__file__).resolve().parents[1] / "apps/backend-python/tests/fixtures/association_ocr_eval"
NUMBER = re.compile(r"[+\-−]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")
PAGE_STATUSES = {"ok", "partial", "error", "engine_unavailable", "unreadable", "missing_input", "business_failed"}
OCR_STATUSES = {"boxes_detected", "no_boxes", "engine_failed", "not_run"}
NUMERIC_COUNTS = (
    "expected_values", "detected_values", "exact_values", "expected_nonvalues",
    "exact_nonvalues", "extra_values", "reviewed_slots",
)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_index(records, key):
    result = {}
    for record in records:
        identity = record[key]
        require(isinstance(identity, str) and identity and identity not in result,
                f"duplicate or invalid {key}: {identity!r}")
        result[identity] = record
    return result


def text_value(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def decimal_value(raw):
    token = unicodedata.normalize("NFKC", raw).strip()
    if NUMBER.fullmatch(token):
        return Decimal(token.replace(",", "").replace("−", "-"))
    return None


def edit_distance(expected, actual):
    previous = list(range(len(actual) + 1))
    for index, expected_character in enumerate(expected, 1):
        current = [index]
        for column, actual_character in enumerate(actual, 1):
            current.append(min(
                previous[column] + 1, current[-1] + 1,
                previous[column - 1] + (expected_character != actual_character),
            ))
        previous = current
    return previous[-1]


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_bbox(bbox, size, label):
    require(isinstance(bbox, list) and len(bbox) == 4 and all(map(finite, bbox))
            and 0 <= bbox[0] < bbox[2] <= size[0] and 0 <= bbox[1] < bbox[3] <= size[1],
            f"invalid pixel bbox at {label}: {bbox!r}")


def in_region(bbox, region):
    x, y = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return region[0] <= x < region[2] and region[1] <= y < region[3]


def nonnegative_int(value):
    return type(value) is int and value >= 0


def validate_run(run, pages, manifest_hash):
    require(run["schema"] == "association-ocr-run-v1", "unexpected run schema")
    require(run["manifest_sha256"] == manifest_hash, "manifest_sha256 mismatch")
    track = run["track"]
    require(track in {"engine", "end_to_end"}, f"invalid track: {track}")
    require(run["kind"] in {"measurement", "replay"}, "invalid run kind")
    engine = run["engine"]
    for key in ("name", "version", "model", "device"):
        require(key in engine and (engine[key] is None or isinstance(engine[key], str)),
                f"invalid engine.{key}")
    require(isinstance(engine["weights"], dict), "engine.weights must be an object")
    for digest in engine["weights"].values():
        require(re.fullmatch("[0-9a-f]{64}", digest), "invalid engine weight SHA-256")
    records = unique_index(run["pages"], "page_id")
    for page_id, record in records.items():
        require(page_id in pages, f"unknown page_id: {page_id}")
        page = pages[page_id]
        require(record["image_sha256"] == page["image_sha256"], f"image_sha256 mismatch: {page_id}")
        status = record["status"]
        require(status in PAGE_STATUSES, f"invalid status at {page_id}: {status}")
        if "ocr_status" in record or "ocr_box_count" in record:
            ocr_status = record.get("ocr_status")
            box_count = record.get("ocr_box_count")
            require(ocr_status in OCR_STATUSES and nonnegative_int(box_count)
                    and (box_count > 0) == (ocr_status == "boxes_detected"),
                    f"invalid raw OCR observation at {page_id}")
        require(status != "business_failed" or track == "end_to_end",
                f"business_failed requires end_to_end at {page_id}")
        if status != "ok":
            require(isinstance(record.get("error"), str) and record["error"].strip(),
                    f"missing error reason at {page_id}")
        for metric in ("elapsed_ms", "peak_rss_bytes"):
            value = record.get(metric)
            require(value is None or (finite(value) and value >= 0), f"invalid {metric} at {page_id}")
        require(record.get("phase") in {None, "cold", "warm"}, f"invalid phase at {page_id}")
        if "review_required" in record:
            require(type(record["review_required"]) is bool, f"invalid review_required at {page_id}")
        if status not in {"ok", "partial"}:
            require("result" not in record, f"unexpected result for {status} at {page_id}")
            continue
        result = record["result"]
        tables = unique_index(result["tables"], "table_id") if track == "end_to_end" else {}
        blocks = result["text_blocks"]
        for item in [*blocks, *result.get("cells", []), *tables.values()]:
            validate_bbox(item["bbox"], page["size"], page_id)
        for block in blocks:
            require(isinstance(block["text"], str), f"invalid block text at {page_id}")
            confidence = block.get("confidence")
            require(confidence is None or (finite(confidence) and 0 <= confidence <= 1),
                    f"invalid confidence at {page_id}")
            if "review_required" in block:
                require(type(block["review_required"]) is bool, f"invalid block review_required at {page_id}")
        if track == "engine":
            require("cells" not in result and "tables" not in result,
                    f"engine track accepts raw text_blocks only: {page_id}")
            continue
        for item in result["cells"]:
            require(item["table_id"] in tables and nonnegative_int(item["row"])
                    and nonnegative_int(item["column"]), f"invalid cell address at {page_id}")
            require(isinstance(item["raw"], str), f"invalid cell raw text at {page_id}")
            if "review_required" in item:
                require(type(item["review_required"]) is bool, f"invalid cell review_required at {page_id}")
        for table in tables.values():
            require(nonnegative_int(table["rows"]) and nonnegative_int(table["columns"]),
                    f"invalid table dimensions at {page_id}")
            for field in ("header_rows", "headers", "merges"):
                require(isinstance(table[field], list), f"invalid {field} at {page_id}")
            link = table["continuation_of"]
            require(link is None or (isinstance(link, list) and len(link) == 2
                                     and all(isinstance(part, str) for part in link)),
                    f"invalid continuation_of at {page_id}")
    return records


def match_tables(pages, records):
    matches = {}
    for page in pages:
        page_id = page["page_id"]
        actual = records.get(page_id, {}).get("result", {}).get("tables", [])
        for expected in page["tables"]:
            candidates = [table for table in actual if in_region(table["bbox"], expected["bbox"])]
            matches[(page_id, expected["table_id"])] = candidates[0] if len(candidates) == 1 else None
        used = Counter(table["table_id"] for (key, _), table in matches.items()
                       if key == page_id and table is not None)
        for expected in page["tables"]:
            address = page_id, expected["table_id"]
            table = matches[address]
            if table and used[table["table_id"]] > 1:
                matches[address] = None
    return matches


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def score_page(page, record, track, matches):
    result = record.get("result", {})
    blocks = result.get("text_blocks", [])
    page_id = page["page_id"]
    status = record.get("status", "missing_record")
    report = {key: page[key] for key in ("page_id", "document_id", "source_page", "group", "split",
                                       "image_sha256", "readability", "uncovered")}
    report["status"] = status
    for key in ("error", "phase", "elapsed_ms", "peak_rss_bytes", "review_required", "ocr_status", "ocr_box_count"):
        if key in record:
            report[key] = record[key]
    text = []
    for region in page["text"]:
        expected = text_value(region["text"])
        actual = text_value("".join(block["text"] for block in blocks
                                    if in_region(block["bbox"], region["bbox"])))
        text.append({"region_id": region["region_id"], "characters": len(expected),
                     "edits": edit_distance(expected, actual)})
    report["text"] = text

    counts = dict.fromkeys(NUMERIC_COUNTS, 0)
    numeric_issues = []
    actual_cells = result.get("cells", []) if track == "end_to_end" else [
        {**block, "raw": block["text"]} for block in blocks
    ]
    assigned = set()
    for cell in page["cells"]:
        table = matches.get((page_id, cell["table_id"]))
        candidates = []
        for index, actual in enumerate(actual_cells):
            if in_region(actual["bbox"], cell["bbox"]):
                if track == "engine" or (table and actual["table_id"] == table["table_id"]
                                         and actual["row"] == cell["row"]
                                         and actual["column"] == cell["column"]):
                    assigned.add(index)
                    candidates.append(actual)
        raw = candidates[0]["raw"] if len(candidates) == 1 else None
        counts["reviewed_slots"] += any(item.get("review_required") is True for item in candidates)
        expected_status = cell["status"]
        if expected_status == "value":
            counts["expected_values"] += 1
            counts["detected_values"] += any(text_value(item["raw"]) for item in candidates)
            value = decimal_value(raw) if raw is not None else None
            exact = value is not None and value == decimal_value(cell["raw"])
            counts["exact_values"] += exact
        else:
            counts["expected_nonvalues"] += 1
            exact = raw is not None and text_value(raw) == text_value(cell["raw"])
            if expected_status == "blank" and track == "engine" and status == "ok" and not candidates:
                exact = True
            counts["exact_nonvalues"] += exact
        if not exact:
            reason = "duplicate" if len(candidates) > 1 else "wrong_value" if candidates else "missed"
            numeric_issues.append({"table_id": cell["table_id"], "row": cell["row"],
                                   "column": cell["column"], "reason": reason, "bbox": cell["bbox"],
                                   "expected": cell["raw"], "actual": [item["raw"] for item in candidates]})
        counts["extra_values"] += sum(
            bool(text_value(item["raw"]))
            for item in candidates[1:] if expected_status == "value"
        )
        counts["extra_values"] += sum(
            decimal_value(item["raw"]) is not None
            for item in candidates if expected_status != "value"
        )
    for index, actual in enumerate(actual_cells):
        if index not in assigned and decimal_value(actual["raw"]) is not None and any(
            in_region(actual["bbox"], scope) for scope in page["numeric_scopes"]
        ):
            counts["extra_values"] += 1
    report["numeric"] = counts
    report["numeric_issues"] = numeric_issues

    checks = []
    table_ids = set()
    for expected in page["tables"]:
        table_id = expected["table_id"]
        actual = matches[(page_id, table_id)]
        if actual:
            table_ids.add(actual["table_id"])
        for field, value in expected.items():
            if field in {"table_id", "bbox"}:
                continue
            available = True
            if field == "continuation_of" and value is not None:
                target = matches.get(tuple(value))
                available = bool(target)
                value = [value[0], target["table_id"]] if target else None
            checks.append({"table_id": table_id, "field": field,
                           "correct": bool(actual and available and field in actual and actual[field] == value)})
        checks.append({"table_id": table_id, "field": "presence", "correct": bool(actual)})
    report["structure"] = checks
    report["extra_tables"] = sum(
        table["table_id"] not in table_ids
        for table in result.get("tables", [])
    ) if page["tables_complete"] else None
    return report


def timing(values):
    return {
        "samples": len(values),
        "p50_ms": statistics.median(values) if values else None,
        "p95_ms": sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None,
    }


def summarize(rows, track):
    numeric = {key: sum(row["numeric"][key] for row in rows) for key in NUMERIC_COUNTS}
    numeric["exact_rate"] = ratio(numeric["exact_values"], numeric["detected_values"])
    numeric["coverage"] = ratio(numeric["detected_values"], numeric["expected_values"])
    numeric["exact_over_expected"] = ratio(numeric["exact_values"], numeric["expected_values"])
    numeric["precision_with_extras"] = ratio(
        numeric["exact_values"], numeric["detected_values"] + numeric["extra_values"],
    )
    numeric["nonvalue_accuracy"] = ratio(numeric["exact_nonvalues"], numeric["expected_nonvalues"])
    numeric["reviewed_slot_rate"] = ratio(
        numeric["reviewed_slots"], numeric["expected_values"] + numeric["expected_nonvalues"],
    )
    text = {key: sum(region[key] for row in rows for region in row["text"])
            for key in ("characters", "edits")}
    text["cer"] = ratio(text["edits"], text["characters"])
    checks = [check for row in rows for check in row["structure"]]
    extra_tables = sum(row["extra_tables"] or 0 for row in rows)
    passed = sum(check["correct"] for check in checks)
    reported_reviews = [row["review_required"] for row in rows if "review_required" in row]
    ocr_statuses = Counter(row["ocr_status"] for row in rows if "ocr_status" in row)
    rss = [row["peak_rss_bytes"] for row in rows if row.get("peak_rss_bytes") is not None]
    return {
        "scheduled_pages": len(rows),
        "page_status": dict(Counter(row["status"] for row in rows)),
        **({"ocr_status": dict(ocr_statuses)} if ocr_statuses else {}),
        "text": text,
        "numeric": numeric,
        "structure": {"supported": track == "end_to_end", "passed": passed,
                      "expected_checks": len(checks), "extra_tables": extra_tables,
                      "accuracy": ratio(passed, len(checks) + extra_tables)},
        "review": {"reported_pages": len(reported_reviews), "flagged_pages": sum(reported_reviews),
                   "flagged_over_reported": ratio(sum(reported_reviews), len(reported_reviews)),
                   "flagged_over_scheduled": ratio(sum(reported_reviews), len(rows))},
        "performance": {
            phase: timing([row["elapsed_ms"] for row in rows
                           if row.get("phase") == phase and row.get("elapsed_ms") is not None
                           and row["status"] in {"ok", "partial", "business_failed"}])
            for phase in ("cold", "warm")
        } | {"peak_rss_bytes": max(rss, default=None), "rss_samples": len(rss)},
    }


def load_manifest(manifest_path):
    manifest = load_json(manifest_path)
    require(manifest["schema"] == "association-ocr-manifest-v1", "unexpected manifest schema")
    return manifest


def score(manifest_path, run_paths, split):
    manifest = load_manifest(manifest_path)
    pages = unique_index(manifest["pages"], "page_id")
    selected = [page for page in pages.values() if split == "all" or page["split"] == split]
    digest = sha256(manifest_path)
    reports = []
    for run_path in run_paths:
        run = load_json(run_path)
        records = validate_run(run, pages, digest)
        matches = match_tables(pages.values(), records)
        grouped = defaultdict(list)
        scored = []
        for page in selected:
            row = score_page(page, records.get(page["page_id"], {}), run["track"], matches)
            scored.append(row)
            grouped[page["group"]].append(row)
        reports.append({
            **{key: run[key] for key in ("run_id", "kind", "track", "engine")},
            "summary": summarize(scored, run["track"]),
            "groups": {key: summarize(group, run["track"]) for key, group in sorted(grouped.items())},
            "pages": scored,
        })
    unique_index(reports, "run_id")
    unavailable = sum(len(doc.get("unretained_pages", [])) for doc in manifest["source_documents"])
    return {"schema": "association-ocr-report-v1", "manifest_sha256": digest, "split": split,
            "source_documents": manifest["source_documents"], "source_unretained_pages": unavailable,
            "runs": reports}


def verify_images(manifest_path, retained_root):
    manifest = load_manifest(manifest_path)
    verified = []
    for page in manifest["pages"]:
        root = retained_root if page["group"] == "retained" else manifest_path.parent
        path = root / page["image"]
        require(sha256(path) == page["image_sha256"], f"image_sha256 mismatch: {page['page_id']}")
        verified.append({"page_id": page["page_id"], "image_sha256": page["image_sha256"]})
    return {"verified_pages": verified}


def render_controlled(manifest_path, output_dir):
    import pymupdf

    manifest = load_manifest(manifest_path)
    documents = [doc for doc in manifest["source_documents"] if doc["group"] == "controlled"]
    rendered = []
    output_dir.mkdir(parents=True, exist_ok=True)
    for document in documents:
        pdf = manifest_path.parent / document["pdf"]
        layout = manifest_path.parent / document["layout"]
        require(sha256(pdf) == document["pdf_sha256"], f"PDF hash mismatch: {pdf}")
        require(sha256(layout) == document["layout_sha256"], f"layout hash mismatch: {layout}")
        raster = document["raster"]
        require(pymupdf.VersionBind == raster["version"],
                f"expected PyMuPDF {raster['version']}, got {pymupdf.VersionBind}")
        with pymupdf.open(pdf) as source:
            for page in manifest["pages"]:
                if page["document_id"] != document["document_id"]:
                    continue
                pixmap = source[page["source_page"] - 1].get_pixmap(
                    dpi=raster["dpi"], colorspace=pymupdf.csRGB, alpha=False,
                )
                data = pixmap.tobytes("png")
                digest = hashlib.sha256(data).hexdigest()
                require(digest == page["image_sha256"], f"rendered image hash mismatch: {page['page_id']}")
                path = output_dir / Path(page["image"]).name
                path.write_bytes(data)
                rendered.append({"page_id": page["page_id"], "path": str(path), "image_sha256": digest})
    return {"rendered_pages": rendered}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("score", "verify-images", "render-controlled"):
        command = commands.add_parser(name)
        command.add_argument("--manifest", type=Path, default=FIXTURES / "manifest.json")
        command.add_argument("--out", type=Path)
    commands.choices["score"].add_argument("--run", type=Path, action="append", required=True)
    commands.choices["score"].add_argument("--split", choices=("all", "development", "holdout"),
                                           default="holdout")
    commands.choices["verify-images"].add_argument("--retained-root", type=Path, required=True)
    commands.choices["render-controlled"].add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "score":
            report = score(args.manifest, args.run, args.split)
        elif args.command == "verify-images":
            report = verify_images(args.manifest, args.retained_root)
        else:
            report = render_controlled(args.manifest, args.output_dir)
        serialized = json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
        if args.out:
            args.out.write_text(serialized, encoding="utf-8")
        else:
            print(serialized, end="")
    except (ImportError, KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
