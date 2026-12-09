"""Convert selected mapping-input-v1 cells using Agent-supplied business bindings."""

from decimal import Decimal
import json
from math import isfinite
import re
from unicodedata import normalize

from .artifacts import _index, _range
from .numeric_table_model import build_numeric_table


_NUMBER = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")


def _decimal(raw):
    text = normalize("NFKC", raw).strip().replace("−", "-")
    if _NUMBER.fullmatch(text):
        return Decimal(text.replace(",", ""))
    return None


def _scalar(value):
    return value is None or type(value) in (str, int, bool) or (
        type(value) is float and isfinite(value)
    )


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _conditions(value):
    if not isinstance(value, dict) or any(
        not _name(key) or not _scalar(item) for key, item in value.items()
    ):
        raise ValueError("invalid_conditions")
    return value


def _measure(value):
    if not isinstance(value, dict) or not all(
        _name(value.get(key)) for key in ("quantity", "unit")
    ):
        raise ValueError("invalid_measure")
    denominator, basis = value.get("denominator"), value.get("basis")
    if denominator is None and basis is None and {"denominator", "basis"} <= value.keys():
        return {"quantity": value["quantity"], "denominator": None, "basis": None, "unit": value["unit"]}
    if not _name(denominator):
        raise ValueError("invalid_measure")
    if isinstance(basis, str):
        amount = _decimal(basis)
    else:
        amount = Decimal(str(basis)) if type(basis) in (int, float) and _scalar(basis) else None
    if amount is None or amount <= 0:
        raise ValueError("invalid_measure_basis")
    return {
        "quantity": value["quantity"], "denominator": denominator, "unit": value["unit"],
        "basis": format(amount, "f") if isinstance(basis, str) else basis,
    }


def _table(tables, table_id):
    if not _name(table_id) or table_id not in tables:
        raise ValueError(f"unknown_table_id: {table_id!r}")
    return tables[table_id]


def _source(table, row, column, *, rowspan=1, colspan=1):
    source = {"table_id": table["table_id"], "page": table["page"], "row": row, "column": column}
    xs, ys = table.get("x_edges", []), table.get("y_edges", [])
    if len(xs) == table["column_count"] + 1 and len(ys) == len(table["grid"]) + 1:
        if column + colspan < len(xs) and row + rowspan < len(ys):
            source["bbox"] = [xs[column], ys[row], xs[column + colspan], ys[row + rowspan]]
    return source


def _axis_specs(specs, field, limit):
    if not isinstance(specs, dict):
        raise ValueError("invalid_axes")
    for name, binding in specs.items():
        if not _name(name) or not isinstance(binding, dict):
            raise ValueError("invalid_axis_binding")
        index = binding.get(field)
        if not _index(index) or index >= limit:
            raise ValueError(f"axis_{field}_outside_grid")
        if type(binding.get("integer", False)) is not bool:
            raise ValueError("invalid_integer_axis")
        if "values" in binding and (
            not isinstance(binding["values"], dict) or any(
                not isinstance(key, str) or not _scalar(value)
                for key, value in binding["values"].items()
            )
        ):
            raise ValueError("invalid_axis_values")
    return specs


def _merge_sources(grid):
    anchors = {}
    for row, cells in enumerate(grid):
        for column, cell in enumerate(cells):
            if not isinstance(cell, list) or cell[1:] == [1, 1]:
                continue
            for y in range(row, min(row + cell[1], len(grid))):
                for x in range(column, min(column + cell[2], len(grid[y]))):
                    if grid[y][x] == -1:
                        location = (y, x)
                        anchors[location] = None if location in anchors else (row, column)
    return anchors


def _axis_value(table, row, column, binding, anchors):
    cell = table["grid"][row][column]
    covered = None
    if cell == -1:
        anchor = anchors.get((row, column))
        if anchor is not None:
            covered = _source(table, row, column)
            row, column = anchor
            cell = table["grid"][row][column]
    raw, rowspan, colspan = cell if isinstance(cell, list) else (None, 1, 1)
    source = _source(table, row, column, rowspan=rowspan, colspan=colspan)
    if covered is not None:
        source["covered_cell"] = covered
    source["raw"] = raw
    if raw is None or not raw.strip():
        return None, source
    text = raw.strip()
    if "values" in binding:
        return binding["values"].get(text), source
    if binding.get("integer"):
        text = normalize("NFKC", text)
        return (int(text) if re.fullmatch(r"[+-]?[0-9]+", text) else None), source
    return text, source


def _value(cell, markers):
    if cell is None:
        return "missing", None, None
    if cell == -1:
        return "unresolved", None, None
    raw = cell[0]
    text = raw.strip()
    if not text:
        return "blank", raw, None
    value = _decimal(text)
    if value is not None:
        return "value", raw, format(value, "f")
    if text in markers:
        return "not_applicable", raw, None
    return "unresolved", raw, None


def _column_conditions(value, width):
    if not isinstance(value, dict):
        raise ValueError("invalid_column_conditions")
    for name, values in value.items():
        if not _name(name) or not isinstance(values, (list, tuple)) or len(values) != width:
            raise ValueError("invalid_column_conditions")
        if not all(map(_scalar, values)):
            raise ValueError("invalid_column_conditions")
    return value


def _region_scope(tables, table, region, evidence):
    grid, width = table["grid"], table["column_count"]
    if not grid:
        raise ValueError("table_has_no_grid")
    r0, r1 = _range(region.get("rows"), len(grid), "row")
    c0, c1 = _range(region.get("columns"), width, "column")
    mode = region.get("mode")
    if mode not in ("cross", "enumerated"):
        raise ValueError("invalid_table_mode")
    if mode == "enumerated" and c1 - c0 != 1:
        raise ValueError("enumerated_value_column_required")
    excluded = region.get("exclude_rows", [])
    if not isinstance(excluded, (list, tuple)) or any(
        not _index(row) or not r0 <= row < r1 for row in excluded
    ):
        raise ValueError("invalid_excluded_rows")
    header = region.get("header")
    scope = {
        "table_id": table["table_id"], "mode": mode, "rows": [r0, r1], "columns": [c0, c1],
        "exclude_rows": sorted(set(excluded)), "evidence": list(evidence),
    }
    if header is not None:
        if not isinstance(header, dict):
            raise ValueError("invalid_header")
        header_table = _table(tables, header.get("table_id"))
        header_start = header.get("column_start", c0)
        if not _index(header_start) or header_start + (c1 - c0) > header_table["column_count"]:
            raise ValueError("header_columns_outside_grid")
        scope["header"] = {"table_id": header_table["table_id"], "column_start": header_start}
    return scope


def _region_observations(tables, table, region, scope, conditions, markers):
    grid, width = table["grid"], table["column_count"]
    r0, r1 = scope["rows"]
    c0, c1 = scope["columns"]
    excluded = set(scope["exclude_rows"])
    header = scope.get("header", {"table_id": table["table_id"], "column_start": c0})
    header_table, header_start = tables[header["table_id"]], header["column_start"]
    inference = table.get("empty_cell_inference")
    inherited_empty_slots = (
        isinstance(inference, dict)
        and inference.get("method") == "inherited_continuation_axis"
        and _index(inference.get("count"))
        and inference["count"] > 0
    )
    row_axes = _axis_specs(region.get("row_axes", {}), "column", width)
    column_axes = _axis_specs(region.get("column_axes", {}), "row", len(header_table["grid"]))
    column_conditions = _column_conditions(region.get("column_conditions", {}), c1 - c0)
    scope.update(
        row_axes=list(row_axes), column_axes=list(column_axes),
        column_conditions={name: list(values) for name, values in column_conditions.items()},
    )
    if len(conditions.keys() | row_axes.keys() | column_axes.keys() | column_conditions.keys()) != (
        len(conditions) + len(row_axes) + len(column_axes) + len(column_conditions)
    ):
        raise ValueError("duplicate_condition_binding")

    row_anchors = _merge_sources(grid) if row_axes or header_table is table and column_axes else {}
    header_anchors = row_anchors
    if header_table is not table and column_axes:
        header_anchors = _merge_sources(header_table["grid"])
    column_specs = column_axes.items()
    column_bindings = {
        column: {
            name: _axis_value(header_table, spec["row"], header_start + column - c0, spec, header_anchors)
            for name, spec in column_specs
        }
        for column in range(c0, c1)
    }
    column_values = {
        column: {name: values[column - c0] for name, values in column_conditions.items()}
        for column in range(c0, c1)
    }
    for row in range(r0, r1):
        if row in excluded:
            continue
        row_bindings = {
            name: _axis_value(table, row, spec["column"], spec, row_anchors)
            for name, spec in row_axes.items()
        }
        for column in range(c0, c1):
            bindings = {**row_bindings, **column_bindings[column]}
            axes = {name: value for name, (value, _) in bindings.items() if value is not None}
            missing_axes = [name for name, (value, _) in bindings.items() if value is None]
            cell = grid[row][column]
            # Recovered continuations serialize unoccupied slots as empty
            # singletons. The table marker can survive a value revision.
            inferred_empty = inherited_empty_slots and cell == ["", 1, 1]
            status, raw, value = _value(None if inferred_empty else cell, markers)
            rowspan, colspan = cell[1:] if isinstance(cell, list) else (1, 1)
            observation = {
                "source": _source(table, row, column, rowspan=rowspan, colspan=colspan),
                "axis_sources": {name: source for name, (_, source) in bindings.items()},
                "conditions": {**conditions, **column_values[column], **axes},
                "raw": raw, "value": value, "status": status,
            }
            if inferred_empty:
                observation["empty_cell_inference"] = {"method": inference["method"]}
            if missing_axes:
                observation.update(status="unresolved", value=None, unknown_conditions=missing_axes)
            yield observation


def _strings(value, error):
    if not isinstance(value, (list, tuple)) or not all(map(_name, value)):
        raise ValueError(error)
    return list(value)


def _unresolved_scopes(artifacts, layout, tables, unresolved):
    if not isinstance(unresolved, (list, tuple)):
        raise ValueError("invalid_unresolved_scopes")
    scopes = []
    for item in unresolved:
        if not isinstance(item, dict) or not _name(item.get("reason")):
            raise ValueError("unresolved_reason_required")
        table = _table(tables, item.get("table_id"))
        scope = {
            "table_id": table["table_id"], "page": table["page"],
            "rows": list(_range(item.get("rows"), table["row_count"], "row")),
            "columns": list(_range(item.get("columns"), table["column_count"], "column")),
            "reason": item["reason"],
            "unknown_conditions": _strings(item.get("unknown_conditions", []), "invalid_unknown_conditions"),
        }
        candidates = item.get("candidates", [])
        if not isinstance(candidates, (list, tuple)):
            raise ValueError("invalid_unresolved_candidates")
        try:
            scope["candidates"] = json.loads(json.dumps(candidates, allow_nan=False))
        except (TypeError, ValueError) as error:
            raise ValueError("invalid_unresolved_candidates") from error
        evidence = item.get("evidence", [])
        artifacts._check_evidence(evidence, layout)
        if not evidence:
            raise ValueError("unresolved_evidence_required")
        scope["evidence"] = list(evidence)
        scopes.append(scope)
    return scopes


def _mark_unresolved(observation, scopes):
    row, column = observation["source"]["row"], observation["source"]["column"]
    matches = [
        scope for scope in scopes
        if scope["rows"][0] <= row < scope["rows"][1]
        and scope["columns"][0] <= column < scope["columns"][1]
    ]
    if matches:
        unknown = list(dict.fromkeys([
            *observation.get("unknown_conditions", []),
            *(name for scope in matches for name in scope["unknown_conditions"]),
        ]))
        observation.update(
            status="unresolved", value=None, unknown_conditions=unknown,
            candidates=[candidate for scope in matches for candidate in scope["candidates"]],
        )
        for name in unknown:
            observation["conditions"].pop(name, None)
        for scope in matches:
            observation["evidence"].extend(scope["evidence"])
    return bool(matches)


def normalize_numeric_tables(artifacts, *, version_id, segments, unresolved=()):
    """Return a JSON-ready batch from an explicit TaskArtifacts layout version.

    Each segment has an id, optional fixed conditions, T02 evidence refs,
    a measure with quantity/denominator/basis/unit, and one or more regions.
    The explicit denominator and quantity define the direction. Regions in
    one segment are linked in input order and retain their physical sources.
    An absolute measure explicitly sets both denominator and basis to null.
    Optional not_applicable lists the segment's exact trimmed source markers.

    A region specifies table_id, mode ("cross" or "enumerated"), zero-based
    half-open rows and columns (default whole grid), and optional evidence
    refs and exclude_rows. Enumerated regions select one value column.
    row_axes maps names to {"column": index}, and column_axes maps names to
    {"row": index}. Bindings can request integer=True or supply values
    mapping trimmed source labels to JSON scalars. Optional column_conditions
    maps a name to a vector aligned to the selected value columns.
    header={"table_id": id, "column_start": index} takes the column labels
    from another table. column_start defaults to the current range's first
    column. Inherited labels retain the source table, page and coordinates.

    The optional unresolved list records table_id, rows/columns, reason,
    evidence and optional candidates and unknown_conditions. Matching
    observations preserve their raw text, omit unknown conditions and have
    a null value with status "unresolved". Scopes can also cover work that
    has no associated observation. A numeric zero has status "value", with
    the exact decimal serialized as text. No unit rescaling is applied.
    Empty placeholders inferred from a continuation axis are missing, with
    their inference method and layout coordinates retained.
    """
    if not _name(version_id):
        raise ValueError("layout_version_required")
    layout = artifacts.read_layout(version_id)
    tables = {table["table_id"]: table for table in layout["tables"]}
    if not isinstance(segments, (list, tuple)):
        raise ValueError("invalid_segments")
    pending = _unresolved_scopes(artifacts, layout, tables, unresolved)
    if not segments and not pending:
        raise ValueError("normalization_scope_required")
    scopes_by_table = {}
    for scope in pending:
        scopes_by_table.setdefault(scope["table_id"], []).append(scope)
    observations = []
    normalized_segments = []
    segment_ids = set()
    for segment in segments:
        if not isinstance(segment, dict):
            raise ValueError("invalid_segment")
        segment_id = segment.get("id")
        if not _name(segment_id) or segment_id in segment_ids:
            raise ValueError("invalid_segment_id")
        segment_ids.add(segment_id)
        conditions = _conditions(segment.get("conditions", {}))
        measure = _measure(segment.get("measure"))
        markers = set(_strings(segment.get("not_applicable", []), "invalid_not_applicable_markers"))
        evidence = segment.get("evidence", [])
        artifacts._check_evidence(evidence, layout)
        regions = segment.get("regions")
        if not isinstance(regions, (list, tuple)) or not regions:
            raise ValueError("segment_regions_required")
        normalized_regions = []
        for region_index, region in enumerate(regions):
            if not isinstance(region, dict):
                raise ValueError("invalid_region")
            table = _table(tables, region.get("table_id"))
            region_evidence = region.get("evidence", [])
            artifacts._check_evidence(region_evidence, layout)
            scope = _region_scope(tables, table, region, region_evidence)
            normalized_regions.append(scope)
            scopes = scopes_by_table.get(table["table_id"], ())
            for observation in _region_observations(tables, table, region, scope, conditions, markers):
                observation.update(
                    segment=segment_id, region_index=region_index, measure=measure,
                    direction={"from": measure["denominator"], "to": measure["quantity"]},
                    evidence=[*evidence, *region_evidence],
                )
                declared = _mark_unresolved(observation, scopes)
                if observation["status"] == "unresolved" and not declared:
                    pending.append({
                        "source": observation["source"], "segment": segment_id,
                        "reason": "unbound_axis" if observation.get("unknown_conditions") else "unreadable_value",
                        "raw": observation["raw"],
                        "evidence": observation["evidence"], "candidates": [],
                    })
                observations.append(observation)
        normalized_segments.append({
            "id": segment_id, "conditions": conditions, "measure": measure,
            "evidence": list(evidence), "regions": normalized_regions,
            "not_applicable": sorted(markers),
        })
    return build_numeric_table(
        layout, artifacts.base_version_id, version_id, normalized_segments, observations, pending,
    )
