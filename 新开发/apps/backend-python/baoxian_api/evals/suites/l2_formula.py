"""Independent scoring of locally retained clause artifacts."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ..models import CaseStatus, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, ResourceMode
from ..models import SideEffectDeclaration, freeze, json_data


_SNAPSHOT = ("source_sha256", "layout_sha256", "layout_version")
_IDENTITY = ("product_id", "document_id", "source", "document_version_id", *_SNAPSHOT)
_COVERAGE = {"terms_covered", "supplemental", "conflict", "unknown", "needs_review", "no_formula"}
_COMPLETE = {"complete", "completed"}


def _digest(data):
    return sha256(data).hexdigest()


def _encoded(value):
    return json.dumps(json_data(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and (type(value) is int or isfinite(value))


def _positive_id(value):
    return type(value) is int and value > 0


def _array(value):
    return isinstance(value, (list, tuple))


def _objects(value):
    return _array(value) and all(isinstance(item, Mapping) for item in value)


def _quote(text):
    return "".join(text.split())


@dataclass(frozen=True, slots=True)
class FrozenClause:
    """Trusted catalog identity and exact original/layout bytes from a frozen input."""

    identity: Mapping
    original: bytes
    layout: bytes

    def __post_init__(self):
        object.__setattr__(self, "identity", freeze(self.identity))
        object.__setattr__(self, "original", bytes(self.original))
        object.__setattr__(self, "layout", bytes(self.layout))

    def verified_layout(self):
        identity = self.identity
        if (any(not _positive_id(identity.get(key)) for key in ("product_id", "document_id"))
                or any(not _text(identity.get(key)) for key in ("source", "document_version_id", "layout_version"))
                or not self.original or _digest(self.original) != identity.get("source_sha256")
                or _digest(self.layout) != identity.get("layout_sha256")):
            raise ValueError("Frozen clause identity or byte hash mismatch")
        layout = json.loads(self.layout)
        expected = {"schema": identity["layout_version"], "document_id": identity["document_id"],
                    "source_sha256": identity["source_sha256"],
                    "document_version_id": identity["document_version_id"]}
        if (not isinstance(layout, dict) or layout.get("document_type") != "terms"
                or any(layout.get(key) != value for key, value in expected.items())):
            raise ValueError("Layout metadata does not match frozen clause")
        return layout


def _page(item):
    return item.get("page_number", item.get("page"))


def _pages(value):
    if _array(value) and value and all(map(_positive_id, value)) and len(set(value)) == len(value):
        return set(value)
    return set()


def _bbox(value):
    return (_array(value) and len(value) == 4 and all(map(_number, value))
            and value[0] < value[2] and value[1] < value[3])


class _LayoutIndex:
    def __init__(self, layout):
        self.layout = layout
        self.pages = {_page(page): page for page in layout["pages"]}
        self.blocks = {(_page(block), block["block_id"]): block for block in layout["blocks"]}
        self.tables = {(_page(table), table["table_id"]): table for table in layout.get("tables", [])}

    def locations(self, page, locator):
        if not isinstance(locator, Mapping):
            return
        if "block_id" in locator and "table_id" not in locator:
            block = self.blocks.get((page, locator["block_id"])) if _text(locator["block_id"]) else None
            if block is not None:
                yield block["raw_text"], block.get("bounding_box"), False, None
        if "table_id" not in locator or "block_id" in locator or not _text(locator["table_id"]):
            return
        table = self.tables.get((page, locator["table_id"]))
        if not table:
            return
        grid = table.get("grid") or []
        rows = _axis(locator, "row", len(grid))
        for row in rows:
            for column in _axis(locator, "column", len(grid[row])):
                cell = grid[row][column]
                if not _array(cell) or len(cell) != 3 or not _text(cell[0]):
                    continue
                x, y = table.get("x_edges", []), table.get("y_edges", [])
                box = None
                if _positive_id(cell[1]) and _positive_id(cell[2]):
                    if row + cell[1] < len(y) and column + cell[2] < len(x):
                        box = [x[column], y[row], x[column + cell[2]], y[row + cell[1]]]
                yield cell[0], box, row not in (table.get("header_rows") or []), (row, column)

    def anchor(self, page, locator, witnesses):
        if not isinstance(locator, Mapping) or page not in self.pages:
            return False
        box = locator.get("bbox")
        if _bbox(box):
            width, height = (self.pages[page].get(key) for key in ("width", "height"))
            if (not _number(width) or not _number(height)
                    or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
                return False
            return any(_bbox(target) and all(target[axis] <= box[axis] + 0.01
                                            and box[axis + 2] <= target[axis + 2] + 0.01
                                            for axis in (0, 1)) for target, _ in witnesses)
        start, end = locator.get("start"), locator.get("end")
        raw = self.pages[page].get("raw_text") or ""
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(raw)
                or not _text(locator.get("quote"))):
            return False
        quote = _quote(locator["quote"])
        return quote == _quote(raw[start:end]) and any(quote in _quote(proof) for _, proof in witnesses)


def _axis(locator, field, size):
    if field in locator:
        value = locator[field]
        return (value,) if type(value) is int and 0 <= value < size and field + "s" not in locator else ()
    bounds = locator.get(field + "s")
    if (_array(bounds) and len(bounds) == 2 and all(type(value) is int for value in bounds)
            and 0 <= bounds[0] < bounds[1] <= size):
        return range(*bounds)
    return ()


class _DraftScore:
    def __init__(self, identity, layout):
        self.identity = identity
        self.index = _LayoutIndex(layout)
        self.findings = []
        self.counts = defaultdict(int)

    def flag(self, code, location, *, review=False):
        self.findings.append({"code": code, "location": location, "review": review})

    def scope(self, draft, allowed_pages):
        scope = draft.get("reading_scope")
        document = scope.get(str(self.identity["document_id"]), scope.get(self.identity["document_id"])) if isinstance(scope, Mapping) else None
        if (not isinstance(document, Mapping) or len(scope) != 1
                or any(document.get(key) != self.identity[key] for key in _SNAPSHOT)):
            self.flag("snapshot_mismatch", "reading_scope")
            return set()
        pages = _pages(document.get("pages"))
        layout = self.index.layout
        readable = {page for page, entry in self.index.pages.items()
                    if entry.get("status") in _COMPLETE | {"completed_with_warnings"}}
        if not pages or not pages <= readable or not pages <= allowed_pages:
            self.flag("invalid_page_scope", "reading_scope.pages")
        complete = document.get("complete")
        if type(complete) is not bool or (complete and (layout.get("status") not in _COMPLETE
                or pages != set(range(1, layout["page_count"] + 1)) or pages != readable
                or any(entry.get("status") not in _COMPLETE for entry in self.index.pages.values()))):
            self.flag("invalid_complete", "reading_scope.complete")
        self.counts["delivered_pages"] = len(pages & readable & allowed_pages)
        return pages & readable & allowed_pages

    def citation(self, item, pages, location, *, needs_quote=True):
        if (item.get("document_id") != self.identity["document_id"]
                or any(item.get(key) != self.identity[key] for key in _SNAPSHOT)):
            self.flag("snapshot_mismatch", location)
            return []
        page, locator, quote = item.get("page"), item.get("reference"), item.get("quote")
        if not _positive_id(page) or page not in pages:
            self.flag("invalid_citation_page", location)
            return []
        candidates = list(self.index.locations(page, locator))
        if needs_quote or "quote" in item:
            self.counts["quotes_total"] += 1
            if not _text(quote):
                self.flag("empty_quote", location)
                return []
            matched = [entry for entry in candidates if _quote(quote) in _quote(entry[0])]
            if not matched:
                self.flag("quote_mismatch", location)
                return []
            self.counts["quotes_matched"] += 1
            return matched
        if not candidates:
            self.flag("invalid_coverage_reference", location)
        return candidates

    def formulas(self, draft, pages, *, check_graph):
        formulas = draft.get("formulas")
        if not _objects(formulas):
            self.flag("invalid_formulas", "formulas")
            return {}
        by_key = {}
        graph = {}
        for index, formula in enumerate(formulas):
            definition = formula.get("definition")
            key = definition.get("result_key") if isinstance(definition, Mapping) else None
            location = f"formulas[{index}]"
            if not _text(key):
                self.flag("invalid_result_key", location)
                continue
            if key in by_key:
                self.flag("duplicate_result_key", location)
            by_key.setdefault(key, formula)
            if (formula.get("document_id") != self.identity["document_id"]
                    or not _positive_id(definition.get("version"))):
                self.flag("invalid_formula_identity", location)
            dependencies = definition.get("dependencies")
            graph[key] = set()
            if not _objects(dependencies):
                self.flag("invalid_dependencies", location)
                dependencies = ()
            for edge in dependencies:
                kind = edge.get("kind")
                if kind == "formula" and _text(edge.get("result_key")):
                    graph[key].add(edge["result_key"])
                elif kind not in ("policy_input", "engine", "missing") or not _text(edge.get("name")):
                    self.flag("invalid_dependencies", location)
            status = formula.get("review_status")
            gap = any(definition.get(field) for field in ("missing_inputs", "unresolved"))
            if status == "supported" and (gap or any(edge.get("kind") == "missing" for edge in dependencies)):
                self.flag("supported_with_gaps", location)
            elif status not in ("supported", "needs_review"):
                self.flag("invalid_review_status", location)
            elif status == "needs_review":
                self.flag("formula_needs_review", location, review=True)
            self.anchors(formula, pages, location)
        if check_graph:
            self.graph(graph)
        return by_key

    def graph(self, graph):
        for key, targets in graph.items():
            if key in targets:
                self.flag("dependency_self_loop", key)
            if targets - graph.keys():
                self.flag("dependency_dangling", key)
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            if len(exc.args[1]) > 2:
                self.flag("dependency_cycle", " -> ".join(exc.args[1]))

    def anchors(self, formula, pages, location):
        evidence = formula.get("evidence")
        if not _objects(evidence) or not evidence:
            self.flag("missing_evidence", location)
            evidence = ()
        boxes = defaultdict(list)
        primary = defaultdict(list)
        table_data = False
        for index, item in enumerate(evidence):
            matches = self.citation(item, pages, f"{location}.evidence[{index}]")
            if matches:
                table_data |= any(data_row for _, _, data_row, _ in matches)
                witnesses = [(box, item["quote"]) for _, box, _, _ in matches]
                boxes[item["page"]].extend(witnesses)
                if item.get("role") == "primary":
                    primary[item["page"]].extend(witnesses)
        position = formula.get("source_position")
        position = position if isinstance(position, Mapping) else {}
        for field in ("location", "result_location"):
            anchor = position.get(field)
            page = anchor.get("page", position.get("page")) if isinstance(anchor, Mapping) else None
            witnesses = primary if field == "location" else boxes
            self.counts["anchors_total"] += 1
            if not _positive_id(page) or page not in witnesses or not self.index.anchor(page, anchor, witnesses[page]):
                self.flag("unstable_anchor", f"{location}.source_position.{field}")
            else:
                self.counts["anchors_matched"] += 1
        expression = formula["definition"].get("expression")
        if isinstance(expression, Mapping) and expression.get("op") == "table" and not table_data:
            self.flag("table_data_evidence_required", location)

    def coverage(self, draft, pages):
        coverage = draft.get("coverage")
        if not _objects(coverage) or not coverage:
            self.flag("invalid_coverage", "coverage")
            return ()
        for index, item in enumerate(coverage):
            location = f"coverage[{index}]"
            status = item.get("status")
            refs = item.get("references")
            if (not _text(item.get("topic")) or not isinstance(status, str) or status not in _COVERAGE
                    or not _objects(refs) or not refs or {"pages", "complete"} & item.keys()):
                self.flag("invalid_coverage", location)
                continue
            for ref in refs:
                self.citation(ref, pages, location, needs_quote=False)
            if status in {"conflict", "unknown", "needs_review"}:
                self.flag("coverage_needs_review", location, review=True)
        return coverage

    def gold(self, gold, formulas, coverage, *, conflicts=(), partial=False):
        if gold is None:
            return
        if gold.get("identity") and any(gold["identity"].get(key) != self.identity[key] for key in _IDENTITY):
            self.flag("gold_snapshot_mismatch", "gold.identity")
            return
        for item in gold["items"]:
            location = item["id"]
            start = len(self.findings)
            self.counts["gold_total"] += 1
            key = item["result_key"]
            formula = formulas.get(key)
            if formula is None:
                if key in conflicts or partial:
                    self.flag("gold_result_unassessed", location, review=True)
                else:
                    self.flag("gold_result_missing", location)
                continue
            if not _matches(formula, item.get("expected", {})):
                self.flag("gold_value_mismatch", location)
            claims = item.get("exact_expression")
            if claims is not None and _encoded(formula["definition"].get("expression")) != _encoded(claims):
                self.flag("gold_expression_mismatch", location)
            evidence = formula.get("evidence")
            if not _objects(evidence):
                evidence = ()
            for expected in item.get("evidence", []):
                locator = {key: value for key, value in expected.items() if key != "quote"}
                if not any(_matches(citation, locator) and _text(citation.get("quote"))
                           and _quote(expected["quote"]) in _quote(citation["quote"]) for citation in evidence):
                    self.flag("gold_evidence_missing", location)
            for expected in item.get("data_cells", []):
                if not self._gold_cell(evidence, expected):
                    self.flag("gold_table_row_missing", location)
            if "coverage" in item and not any(_matches(row, item["coverage"]) for row in coverage):
                self.flag("gold_coverage_missing", location)
            self.counts["gold_matched"] += len(self.findings) == start

    def _gold_cell(self, evidence, expected):
        if not _objects(evidence):
            return False
        for citation in evidence:
            locator = citation.get("reference")
            quote = citation.get("quote")
            if (citation.get("page") != expected["page"] or not isinstance(locator, Mapping)
                    or locator.get("table_id") != expected["table_id"] or not _text(quote)):
                continue
            for text, _, data_row, cell in self.index.locations(expected["page"], locator):
                if (data_row and cell == (expected["row"], expected["column"])
                        and _quote(expected["quote"]) in _quote(quote) in _quote(text)):
                    return True
        return False

    def result(self, usage=None, **trace):
        status = CaseStatus.PASSED
        if any(not row["review"] for row in self.findings):
            status = CaseStatus.FAILED
        elif self.findings:
            status = CaseStatus.PENDING_REVIEW
        metrics = {}
        for name, prefix in (("quote_accuracy", "quotes"), ("anchor_accuracy", "anchors"),
                             ("gold_accuracy", "gold")):
            if self.counts[f"{prefix}_total"]:
                metrics[name] = self.counts[f"{prefix}_matched"] / self.counts[f"{prefix}_total"]
        codes = {row["code"] for row in self.findings}
        metrics["dependency_integrity"] = int(not codes & {
            "invalid_dependencies", "invalid_result_key", "duplicate_result_key",
            "dependency_dangling", "dependency_self_loop", "dependency_cycle", "supported_with_gaps",
        })
        metrics["coverage_integrity"] = int(not codes & {
            "invalid_coverage", "invalid_coverage_reference", "gold_coverage_missing", "gold_result_missing",
        })
        usage = usage or {}
        return EvalResult(
            status, ", ".join(sorted(codes)),
            tokens=usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
            cost=usage.get("cost", 0), deterministic_metrics=metrics,
            trace={"findings": self.findings, "counts": dict(self.counts), "usage": usage, **trace},
        )


def _matches(actual, expected):
    if isinstance(expected, Mapping):
        return isinstance(actual, Mapping) and all(
            key in actual and _matches(actual[key], value) for key, value in expected.items()
        )
    if _array(expected):
        return _array(actual) and all(any(_matches(entry, item) for entry in actual) for item in expected)
    return type(actual) is type(expected) and actual == expected


def _score(scoring, draft, allowed_pages, *, check_graph=True):
    if not isinstance(draft, Mapping):
        scoring.flag("invalid_draft", "draft")
        return {}, ()
    if draft.get("product_id") != scoring.identity["product_id"]:
        scoring.flag("product_mismatch", "product_id")
    pages = scoring.scope(draft, allowed_pages)
    return scoring.formulas(draft, pages, check_graph=check_graph), scoring.coverage(draft, pages)


def score_draft(clause, draft, gold=None):
    """Check a single-product, single-clause draft against frozen bytes and optional gold."""
    try:
        layout = clause.verified_layout()
    except (ValueError, UnicodeError) as exc:
        return EvalResult(CaseStatus.FAILED, str(exc), trace={
            "findings": [{"code": "snapshot_mismatch", "location": "snapshot", "review": False}],
        })
    scoring = _DraftScore(clause.identity, layout)
    formulas, coverage = _score(scoring, draft, set(scoring.index.pages))
    scoring.gold(gold, formulas, coverage)
    if layout["page_count"] >= 20:
        scoring.flag("long_clause_manifest_required", "draft", review=True)
    return scoring.result(long_clause_rollout=False)


_MANIFEST = "l2-clause-manifest-v1"


def _local(root, name):
    if not _text(name) or Path(name).is_absolute() or Path(name).drive:
        raise ValueError("Artifact requires an explicit relative path")
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Artifact path is outside the manifest directory")
    return path


def _segment_pages(index, segment):
    planned = _pages(segment["planned_pages"])
    if not planned or not planned <= index.pages.keys():
        raise ValueError("Invalid segment planned pages")
    shared = segment["shared_definitions"]
    continuation = segment["continuation_refs"]
    if not _objects(shared) or not _objects(continuation):
        raise ValueError("Invalid shared or continuation references")
    context = set()
    for item in shared:
        page = item.get("page")
        if not _positive_id(page) or not list(index.locations(page, item.get("reference"))):
            raise ValueError("Unknown shared definition")
        context.add(page)
    for item in continuation:
        page, table_id = item.get("page"), item.get("table_id")
        if not _positive_id(page) or not _text(table_id) or (page, table_id) not in index.tables:
            raise ValueError("Unknown continuation table")
        context.add(page)
    return planned | context


def _segment_input(identity, index, segment, pages):
    return _encoded({
        "identity": {key: identity[key] for key in _IDENTITY},
        "segment_id": segment["segment_id"], "planned_pages": segment["planned_pages"],
        "shared_definitions": segment["shared_definitions"], "continuation_refs": segment["continuation_refs"],
        "pages": [index.pages[page] for page in sorted(pages)],
        "blocks": [block for (page, _), block in index.blocks.items() if page in pages],
        "tables": [table for (page, _), table in index.tables.items() if page in pages],
    })


def segment_input(clause, segment):
    """Build the canonical input bytes whose delivery an attempt must attest."""
    index = _LayoutIndex(clause.verified_layout())
    return _segment_input(clause.identity, index, segment, _segment_pages(index, segment))


def _events(body, attempt, scoring, *, selected):
    location = attempt["attempt_id"]
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    if not _objects(events):
        raise ValueError("Event records must be JSON objects")
    usage = dict.fromkeys(("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens",
                           "log_crops", "model_payload_truncations", "usage_records", "cost_records"), 0)
    usage.update(elapsed_seconds=None, cost=None, termination=None)
    costs = []
    delivered = set()
    native_steps = set()
    flags = []
    for event in events:
        kind = event.get("type")
        if kind == "model_payload":
            direction = event.get("direction")
            if (event.get("attempt_id") != location or direction not in ("input", "output")
                    or direction in delivered):
                flags.append(("invalid_model_payload_receipt", False))
            elif event.get("complete") is False:
                flags.append(("model_payload_truncated", False))
                usage["model_payload_truncations"] += 1
            elif event.get("complete") is not True or event.get("sha256") != attempt[f"{direction}_sha256"]:
                flags.append(("model_payload_hash_mismatch", False))
            else:
                delivered.add(direction)
        elif kind == "log_crop" or (kind in ("tool_call", "tool_result", "thinking")
                                     and event.get("truncated") is True):
            usage["log_crops"] += 1
        elif kind == "attempt_end":
            elapsed = event.get("elapsed_seconds")
            if (event.get("attempt_id") != location or usage["termination"] is not None
                    or not _text(event.get("status")) or not _number(elapsed) or elapsed < 0):
                raise ValueError("Invalid attempt timing")
            usage.update(termination=event["status"], elapsed_seconds=elapsed)
            if event["status"] in ("length", "max_tokens", "context_length", "truncated"):
                flags.append(("model_payload_truncated", False))
                usage["model_payload_truncations"] += 1
        if kind == "usage":
            _add_usage(usage, event, costs)
        elif kind == "status" and event.get("phase") == "step_end" and "usage" in event:
            step = event["turn"], event["step"]
            if step in native_steps:
                raise ValueError("Repeated usage for an attempt step")
            native_steps.add(step)
            native = event["usage"]
            _add_usage(usage, {
                "input_tokens": native["inputTokens"] + native.get("cacheReadTokens", 0)
                + native.get("cacheWriteTokens", 0),
                "output_tokens": native["outputTokens"], "cached_tokens": native.get("cacheReadTokens", 0),
                "cache_write_tokens": native.get("cacheWriteTokens", 0),
            }, costs)
    if native_steps and any(event.get("type") == "usage" for event in events):
        raise ValueError("Mixed usage event conventions")
    if costs:
        usage["cost"] = round(sum(costs), 12)
    if delivered != {"input", "output"}:
        flags.append(("model_delivery_unverified", True))
    if usage["termination"] != "completed":
        flags.append(("attempt_incomplete", True))
    usage["payloads_verified"] = sorted(delivered)
    usage["findings"] = sorted({code for code, _ in flags})
    if selected:
        for code, review in dict.fromkeys(flags):
            scoring.flag(code, location, review=review)
    return usage


def _add_usage(usage, event, costs):
    fields = ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens")
    tokens = [event.get(key, 0 if key == "cache_write_tokens" else None) for key in fields]
    if (any(type(value) is not int or value < 0 for value in tokens)
            or tokens[2] + tokens[3] > tokens[0]):
        raise ValueError("Invalid token usage")
    for key, value in zip(fields, tokens):
        usage[key] += value
    usage["usage_records"] += 1
    if "cost" in event:
        cost = event["cost"]
        if not _number(cost) or cost < 0:
            raise ValueError("Invalid recorded cost")
        costs.append(cost)
        usage["cost_records"] += 1


def _rollup(attempts):
    summary = {key: sum(item[key] for item in attempts) for key in (
        "input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens", "log_crops",
        "model_payload_truncations", "usage_records", "cost_records",
    )}
    elapsed = sorted(item["elapsed_seconds"] for item in attempts if item["elapsed_seconds"] is not None)
    summary.update(
        attempts=len(attempts), elapsed_seconds=round(sum(elapsed), 12), elapsed_records=len(elapsed),
        cost=round(sum(item["cost"] or 0 for item in attempts), 12),
        cost_complete=(summary["cost_records"] == summary["usage_records"]
                       and bool(attempts) and all(item["cost_records"] for item in attempts)),
        retries=sum(not item["selected"] for item in attempts),
    )
    for percentile in (50, 95):
        summary[f"attempt_elapsed_p{percentile}"] = (
            elapsed[(len(elapsed) * percentile + 99) // 100 - 1] if elapsed else None
        )
    return summary


def _unique(items):
    keyed = {_encoded(item): item for item in items}
    return [keyed[key] for key in sorted(keyed)]


def _merge(groups):
    merged = {}
    conflicts = {}
    for key, candidates in groups.items():
        payloads = [{field: value for field, value in formula.items() if field != "evidence"}
                    for _, _, formula in candidates]
        if len({_encoded(payload) for payload in payloads}) != 1:
            conflicts[key] = [{"segment_id": segment_id, "attempt_id": attempt_id, "formula": formula}
                              for segment_id, attempt_id, formula in candidates]
            continue
        merged[key] = {**payloads[0], "evidence": _unique(
            entry for _, _, formula in candidates for entry in (formula.get("evidence") or [])
        )}
    return merged, conflicts


def _structural_error(code, message):
    return EvalResult(CaseStatus.FAILED, message, trace={
        "long_clause_rollout": False,
        "findings": [{"code": code, "location": "manifest", "review": False}],
    })


def score_manifest(path, gold=None, *, candidate_manifest=None):
    """Score a frozen manifest or an independently produced manifest with the same gold."""
    path = Path(path).resolve()
    try:
        if candidate_manifest is not None:
            candidate = Path(candidate_manifest).resolve()
            if candidate == path:
                raise ValueError("Candidate manifest must be separate from the frozen replay")
            path = candidate
        manifest = json.loads(path.read_bytes())
        if not isinstance(manifest, Mapping) or manifest.get("schema") != _MANIFEST:
            raise ValueError("Unsupported clause manifest")
        if manifest.get("status") == "pending_review":
            return EvalResult(CaseStatus.PENDING_REVIEW, manifest["reason"], trace={
                "long_clause_rollout": False, "findings": [
                    {"code": "unverified_long_clause", "location": "manifest", "review": True},
                ],
            })
        if manifest.get("status") != "ready":
            raise ValueError("Invalid manifest status")
        clause = FrozenClause(manifest["identity"], _local(path.parent, manifest["original"]).read_bytes(),
                              _local(path.parent, manifest["layout"]).read_bytes())
        try:
            layout = clause.verified_layout()
        except (ValueError, UnicodeError) as exc:
            return _structural_error("snapshot_mismatch", str(exc))
        return _score_manifest(path.parent, manifest, clause.identity, layout, gold,
                               external_candidate=candidate_manifest is not None)
    except (KeyError, ValueError, TypeError, OSError) as exc:
        return _structural_error("invalid_manifest", str(exc))


def _score_manifest(root, manifest, identity, layout, gold, *, external_candidate):
    scoring = _DraftScore(identity, layout)
    pages = _pages(manifest["planned_pages"])
    segments = manifest["segments"]
    if not pages or not pages <= scoring.index.pages.keys() or not _objects(segments) or not segments:
        raise ValueError("Manifest requires a valid page plan and segments")
    seen_segments = set()
    attempts = {}
    planned = set()
    delivered = set()
    input_delivered = set()
    groups = defaultdict(list)
    owners = {}
    coverage = []
    for segment in segments:
        segment_id = segment["segment_id"]
        if not _text(segment_id) or segment_id in seen_segments:
            raise ValueError("Duplicate or missing segment ID")
        seen_segments.add(segment_id)
        own_pages = _pages(segment["planned_pages"])
        if own_pages & planned:
            raise ValueError("Segment plans overlap; use shared references for common pages")
        planned.update(own_pages)
        owners.update(dict.fromkeys(own_pages, segment_id))
        allowed = _segment_pages(scoring.index, segment)
        expected_input = _segment_input(identity, scoring.index, segment, allowed)
        selected = segment["selected_attempt_id"]
        found = False
        if not _objects(segment["attempts"]):
            raise ValueError("Invalid attempt list")
        for attempt in segment["attempts"]:
            attempt_id = attempt["attempt_id"]
            if not _text(attempt_id) or attempt_id in attempts:
                raise ValueError("Duplicate or missing attempt ID")
            active = attempt_id == selected
            receipt = _events(_local(root, attempt["events"]).read_bytes(), attempt, scoring, selected=active)
            attempts[attempt_id] = {**receipt, "selected": active, "segment_id": segment_id}
            source = _local(root, attempt["input"]).read_bytes()
            output_name = attempt.get("output")
            output = _local(root, output_name).read_bytes() if output_name is not None else None
            if (_digest(source) != attempt["input_sha256"] or source != expected_input
                    or (output is not None and _digest(output) != attempt.get("output_sha256"))
                    or (output is None and attempt.get("output_sha256") is not None)):
                scoring.flag("segment_hash_mismatch", attempt_id)
                continue
            if not active:
                continue
            found = True
            if "input" in receipt["payloads_verified"]:
                input_delivered.update(own_pages)
            if output is None:
                scoring.flag("selected_attempt_missing_output", attempt_id, review=True)
                continue
            if receipt["findings"]:
                continue
            draft = json.loads(output)
            formulas, claims = _score(scoring, draft, allowed, check_graph=False)
            for key, formula in formulas.items():
                groups[key].append((segment_id, attempt_id, formula))
            coverage.extend(claims)
            if isinstance(draft, Mapping):
                scope = draft.get("reading_scope")
                if isinstance(scope, Mapping) and isinstance(scope.get(str(identity["document_id"])), Mapping):
                    received = _pages(scope[str(identity["document_id"])].get("pages"))
                    delivered.update(received & own_pages)
        if not found:
            scoring.flag("selected_attempt_missing", segment_id)
    if planned != pages:
        scoring.flag("segment_plan_mismatch", "planned_pages")
    if delivered != pages:
        scoring.flag("incomplete_page_delivery", "planned_pages", review=True)
    formulas, conflicts = _merge(groups)
    for key in conflicts:
        scoring.flag("segment_result_conflict", key, review=True)
    graph = {key: {edge["result_key"] for edge in formula["definition"].get("dependencies", [])
                   if isinstance(edge, Mapping) and edge.get("kind") == "formula" and _text(edge.get("result_key"))}
             for key, formula in formulas.items()
             if _array(formula["definition"].get("dependencies", []))}
    scoring.graph({key: targets - conflicts.keys() for key, targets in graph.items()})
    coverage = _unique(coverage)
    scoring.gold(gold, formulas, coverage, conflicts=conflicts, partial=delivered != pages)
    scoring.counts["delivered_pages"] = len(delivered)
    long_clause = layout["page_count"] >= 20
    if long_clause:
        if not (gold and gold.get("identity") and gold.get("items")):
            scoring.flag("long_clause_gold_required", "gold", review=True)
        if len(segments) < 2 or pages != set(range(1, layout["page_count"] + 1)):
            scoring.flag("long_clause_segment_plan_incomplete", "planned_pages", review=True)
        _check_rollout_structure(scoring, gold, owners, groups, formulas, graph)
    gold_complete = (scoring.counts["gold_total"] > 0
                     and scoring.counts["gold_matched"] == scoring.counts["gold_total"])
    return scoring.result(
        _rollup(list(attempts.values())), identity={key: identity[key] for key in _IDENTITY},
        segment_count=len(segments), planned_pages=sorted(pages), delivered_pages=sorted(delivered),
        model_input_delivered_pages=sorted(input_delivered),
        page_delivery_status="complete" if delivered == pages and planned == pages else "partial",
        attempts=attempts, formulas=formulas, conflicts=conflicts, coverage=coverage,
        candidate_source="external_candidate" if external_candidate else "frozen_replay",
        long_clause_rollout=long_clause and external_candidate and gold_complete and not scoring.findings,
    )


def _check_rollout_structure(scoring, gold, owners, groups, formulas, graph):
    # Appendix-only pages may be documented in the independently reviewed gold.
    # Any appendix responsibility listed as gold still requires a matching formula.
    body_pages = owners.keys() - set((gold or {}).get("appendix_pages", []))
    body_segments = {owners[page] for page in body_pages}
    covered_segments = set()
    formula_segments = {}
    cross_segment_evidence = False
    for key, formula in formulas.items():
        position = formula.get("source_position")
        source_page = position.get("page") if isinstance(position, Mapping) else None
        if not _positive_id(source_page):
            continue
        segment_id = owners.get(source_page)
        if not any(origin == segment_id for origin, _, _ in groups[key]):
            continue
        covered_segments.add(segment_id)
        formula_segments[key] = segment_id
        for item in formula["evidence"]:
            page = item.get("page") if isinstance(item, Mapping) else None
            evidence_segment = owners.get(page) if _positive_id(page) else None
            cross_segment_evidence |= evidence_segment is not None and evidence_segment != segment_id
    for segment_id in sorted(body_segments - covered_segments):
        scoring.flag("long_clause_body_segment_without_formula", segment_id, review=True)
    cross_segment_dependency = any(
        key in formula_segments and target in formula_segments
        and formula_segments[key] != formula_segments[target]
        for key, targets in graph.items() for target in targets
    )
    if not cross_segment_evidence and not cross_segment_dependency:
        scoring.flag("long_clause_cross_segment_structure_missing", "segments", review=True)


def compare_replays(single_manifest, segmented_manifest, gold=None):
    """Compare canonical merged results, anchors, evidence and coverage on one frozen layout."""
    single, segmented = (score_manifest(path, gold) for path in (single_manifest, segmented_manifest))
    trace = {"single": single.trace, "segmented": segmented.trace,
             "single_usage": single.trace.get("usage", {}), "segmented_usage": segmented.trace.get("usage", {})}
    status = CaseStatus.PASSED
    message = ""
    if CaseStatus.FAILED in (single.status, segmented.status):
        status, message = CaseStatus.FAILED, "replay_failed"
    elif "formulas" not in single.trace or "formulas" not in segmented.trace:
        status, message = CaseStatus.PENDING_REVIEW, "replay_pending_review"
    elif (single.trace["segment_count"] != 1 or segmented.trace["segment_count"] < 2
          or any(single.trace[key] != segmented.trace[key] for key in ("identity", "planned_pages"))):
        status, message = CaseStatus.FAILED, "replay_inputs_incomparable"
    elif any(single.trace[key] != segmented.trace[key] for key in ("formulas", "coverage")):
        if single.trace["conflicts"] or segmented.trace["conflicts"]:
            status, message = CaseStatus.PENDING_REVIEW, "replay_segment_conflict"
        else:
            status, message = CaseStatus.FAILED, "replay_output_mismatch"
    elif CaseStatus.PENDING_REVIEW in (single.status, segmented.status):
        status, message = CaseStatus.PENDING_REVIEW, "replay_pending_review"
    return EvalResult(status, message, tokens=single.tokens + segmented.tokens, cost=single.cost + segmented.cost,
                      deterministic_metrics={"replay_consistency": int(status == CaseStatus.PASSED)},
                      trace=trace)


def _manifest_files(path):
    manifest = json.loads(path.read_bytes())
    yield path
    if manifest.get("status") == "ready":
        for field in ("original", "layout"):
            yield _local(path.parent, manifest[field])
        for segment in manifest["segments"]:
            for attempt in segment["attempts"]:
                for field in ("input", "output", "events"):
                    if attempt.get(field) is not None:
                        yield _local(path.parent, attempt[field])


def register_l2_formula(registry, case_index):
    """Register explicit local artifacts with the evaluation core and its input fingerprint."""
    case_index = Path(case_index).resolve()
    indexed = json.loads(case_index.read_bytes())
    cases = []
    for entry in indexed:
        kind = entry["kind"]
        names = {"draft": ("original", "layout", "draft", "gold"),
                 "manifest": ("manifest", "candidate_manifest", "gold"),
                 "compare": ("single", "segmented", "gold")}[kind]
        paths = {name: _local(case_index.parent, entry[name]) for name in names if name in entry}
        files = [case_index]
        for name, path in paths.items():
            if name in ("manifest", "candidate_manifest", "single", "segmented"):
                files.extend(_manifest_files(path))
            else:
                files.append(path)
        cases.append(EvalCase(entry["case_id"], {"kind": kind, **{key: str(path) for key, path in paths.items()}},
                              tuple(entry.get("tags", [])), tuple(dict.fromkeys(files))))
    registry.register(
        EvalSuiteSpec("l2_formula", (ResourceMode.FROZEN,), (ModelMode.REPLAY,),
                      side_effects=SideEffectDeclaration(reads=("local frozen artifacts",)),
                      tags=("l2", "formula")),
        cases, _run_case,
    )


def _run_case(case, _context):
    inputs = case.inputs
    gold = json.loads(Path(inputs["gold"]).read_bytes()) if "gold" in inputs else None
    if inputs["kind"] == "manifest":
        return score_manifest(inputs["manifest"], gold, candidate_manifest=inputs.get("candidate_manifest"))
    if inputs["kind"] == "compare":
        return compare_replays(inputs["single"], inputs["segmented"], gold)
    return score_draft(
        FrozenClause(gold["identity"], Path(inputs["original"]).read_bytes(), Path(inputs["layout"]).read_bytes()),
        json.loads(Path(inputs["draft"]).read_bytes()), gold,
    )
