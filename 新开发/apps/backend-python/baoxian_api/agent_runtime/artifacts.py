"""Read a task's source evidence and persist task-local layout versions."""

from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import pdfplumber
from pdfplumber.utils import extract_text, extract_words

from ..numeric_pdf.models import require_hash
from ..numeric_pdf.tables import GlyphIndex
from ..numeric_pdf.text_geometry import text_tolerances


def _local_path(path):
    path = Path(path)
    if os.name != "nt" or str(path).startswith(("\\\\?\\", "\\\\.\\")):
        return path
    # Win32 rename and file access accept extended paths without global
    # long-path settings. Normalize the absolute path before adding the prefix.
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def _json_bytes(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def _write_bytes(path, data):
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path):
    return json.loads(path.read_bytes())


def _find(items, key, identifier):
    if isinstance(identifier, str) and identifier:
        for item in items:
            if item.get(key) == identifier:
                return item
    raise ValueError(f"unknown_{key}: {identifier!r}")


def _index(value):
    return type(value) is int and value >= 0


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _range(value, size, name):
    if value is None:
        return 0, size
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or not all(_index(index) for index in value) or not value[0] < value[1] <= size):
        raise ValueError(f"invalid_{name}_range")
    return tuple(value)


def _box(value, page_box):
    if (not isinstance(value, (tuple, list)) or len(value) != 4
            or not all(_number(point) for point in value)):
        raise ValueError("invalid_bbox")
    x0, top, x1, bottom = value
    px0, ptop, px1, pbottom = page_box
    if not (px0 <= x0 < x1 <= px1 and ptop <= top < bottom <= pbottom):
        raise ValueError("bbox_outside_page")
    return list(value)


def _cell_value(value):
    return (value is None or type(value) is int and value == -1
            or isinstance(value, list) and len(value) == 3 and isinstance(value[0], str)
            and all(type(span) is int and span >= 1 for span in value[1:]))


def _check_table_updates(table, updates):
    if {"grid", "row_count", "column_count"} & updates.keys():
        grid, rows, columns = table["grid"], table["row_count"], table["column_count"]
        if (not _index(rows) or not _index(columns) or not isinstance(grid, list)
                or grid and (len(grid) != rows or any(
                    not isinstance(row, list) or len(row) != columns
                    or not all(_cell_value(value) for value in row) for row in grid
                ))):
            raise ValueError("invalid_table_grid")
    for key in {"x_edges", "y_edges"} & updates.keys():
        edges = table[key]
        if (not isinstance(edges, list) or not all(_number(edge) for edge in edges)
                or any(left >= right for left, right in zip(edges, edges[1:]))):
            raise ValueError(f"invalid_{key}")


class TaskArtifacts:
    """Bind one PDF to one base layout in a caller-owned task directory.

    Pass PDF bytes or a path, and a mapping-input-v1 dict or JSON path. Page
    numbers are one-based. Rectangles use the parser's native PDF points
    [x0, top, x1, bottom], with no rescaling or coordinate conversion.
    """

    def __init__(self, pdf, layout, task_dir):
        self._pdf = pdf if isinstance(pdf, bytes) else _local_path(pdf).read_bytes()
        base = layout if isinstance(layout, dict) else _read_json(_local_path(layout))
        if not isinstance(base, dict) or base.get("schema") != "mapping-input-v1":
            raise ValueError("mapping_input_v1_required")
        if not isinstance(base.get("tables"), list) or not isinstance(base.get("contexts"), list):
            raise ValueError("invalid_layout_collections")
        self.source_sha256 = sha256(self._pdf).hexdigest()
        if base.get("source_sha256") != self.source_sha256:
            raise ValueError("file_hash_mismatch")
        with pdfplumber.open(BytesIO(self._pdf)) as document:
            self._page_boxes = [page.bbox for page in document.pages]
        if not self._page_boxes:
            raise ValueError("pdf_has_no_pages")

        data = _json_bytes(base)
        self.base_version_id = sha256(data).hexdigest()
        self._task_dir = _local_path(task_dir)
        self._base_path = self._task_dir / "base-layout.json"
        self._current_path = self._task_dir / "current-version.json"
        self._result_path = self._task_dir / "result.json"
        self._revision_lock = Lock()
        self._task_dir.mkdir(parents=True, exist_ok=True)
        if self._base_path.exists():
            if sha256(_json_bytes(_read_json(self._base_path))).hexdigest() != self.base_version_id:
                raise ValueError("task_base_layout_mismatch")
        else:
            _write_bytes(self._base_path, data)

    @property
    def current_version_id(self):
        """The most recently saved revision, or the base layout on a new task."""
        try:
            return _read_json(self._current_path)
        except FileNotFoundError:
            return self.base_version_id

    def _revision_path(self, version_id):
        require_hash(version_id, "version_id")
        return self._task_dir / "revisions" / f"{version_id}.json"

    def _read_revision(self, version_id):
        try:
            data = self._revision_path(version_id).read_bytes()
        except FileNotFoundError:
            raise ValueError(f"unknown_version_id: {version_id!r}") from None
        revision = json.loads(data)
        if (sha256(data).hexdigest() != version_id
                or revision["base_version_id"] != self.base_version_id):
            raise ValueError("revision_version_mismatch")
        return revision

    def read_layout(self, version_id=None):
        """Read the selected layout, defaulting to the current version."""
        version_id = self.current_version_id if version_id is None else version_id
        if version_id == self.base_version_id:
            return _read_json(self._base_path)
        return self._read_revision(version_id)["layout"]

    def read_version(self, version_id=None):
        """Read lineage and evidence for one version, without the full layout."""
        version_id = self.current_version_id if version_id is None else version_id
        if version_id == self.base_version_id:
            return {
                "version_id": version_id, "base_version_id": version_id,
                "parent_version_id": None, "source_sha256": self.source_sha256,
                "changed_regions": [], "changes": [], "evidence": [],
            }
        revision = self._read_revision(version_id)
        del revision["layout"]
        return {"version_id": version_id, **revision}

    def version_chain(self, version_id=None):
        """Read versions from the base layout through the selected revision."""
        chain = [self.read_version(version_id)]
        while chain[-1]["parent_version_id"] is not None:
            chain.append(self.read_version(chain[-1]["parent_version_id"]))
        return list(reversed(chain))

    def read_table(self, table_id, *, version_id=None, rows=None, columns=None):
        """Read one table or slice its grid using zero-based half-open ranges.

        Slices keep source grid offsets and absolute edges. A slice bbox is
        available when both grid axes have edges, and table_bbox keeps the
        physical table's original extent. Merge markers retain their meaning.
        """
        table = _find(self.read_layout(version_id)["tables"], "table_id", table_id)
        if rows is None and columns is None:
            return table
        grid = table["grid"]
        if not grid:
            raise ValueError("table_has_no_grid")
        r0, r1 = _range(rows, len(grid), "row")
        c0, c1 = _range(columns, table["column_count"], "column")
        xs = table["x_edges"][c0:c1 + 1]
        ys = table["y_edges"][r0:r1 + 1]
        bbox = [xs[0], ys[0], xs[-1], ys[-1]] if (
            len(xs) == c1 - c0 + 1 and len(ys) == r1 - r0 + 1
        ) else None
        return {
            "table_id": table_id, "page": table["page"], "bbox": bbox,
            "table_bbox": table["bbox"], "grid_origin": [r0, c0],
            "x_edges": xs, "y_edges": ys, "grid": [row[c0:c1] for row in grid[r0:r1]],
        }

    def _page_box(self, page):
        if not _index(page) or not 1 <= page <= len(self._page_boxes):
            raise ValueError(f"unknown_page: {page!r}")
        return self._page_boxes[page - 1]

    def read_region(self, page, bbox=None):
        """Re-extract native glyphs selected by centre, returning text and absolute word boxes."""
        page_box = self._page_box(page)
        region = list(page_box) if bbox is None else _box(bbox, page_box)
        with pdfplumber.open(BytesIO(self._pdf), pages=[page]) as document:
            source = document.pages[0]
            x_tolerance, y_tolerance = text_tolerances(source)
            tolerances = {"x_tolerance": x_tolerance, "y_tolerance": y_tolerance}
            chars = source.chars if bbox is None else GlyphIndex(source.chars).within(region)
            words = extract_words(chars, **tolerances)
            result = extract_text(chars, **tolerances)
        return {
            "source_sha256": self.source_sha256, "page": page, "bbox": region, "text": result,
            "words": [
                {"text": word["text"], "bbox": [word[k] for k in ("x0", "top", "x1", "bottom")]}
                for word in words
            ],
        }

    def _check_evidence(self, evidence, layout):
        if not isinstance(evidence, (list, tuple)):
            raise ValueError("invalid_evidence")
        for item in evidence:
            if not isinstance(item, dict):
                raise ValueError("invalid_evidence_reference")
            if item.get("source_sha256", self.source_sha256) != self.source_sha256:
                raise ValueError("evidence_source_mismatch")
            page = item.get("page")
            page_box = self._page_box(page)
            if "bbox" in item:
                _box(item["bbox"], page_box)
            if "table_id" in item:
                table = _find(layout["tables"], "table_id", item["table_id"])
                if table["page"] != page:
                    raise ValueError("evidence_table_page_mismatch")
            if "context_id" in item:
                context = _find(layout["contexts"], "context_id", item["context_id"])
                if context["page"] != page:
                    raise ValueError("evidence_context_page_mismatch")

    def _record_region(self, record):
        page = record.get("page")
        return {"page": page, "bbox": _box(record.get("bbox"), self._page_box(page))}

    def _apply_change(self, layout, change):
        if not isinstance(change, dict):
            raise ValueError("invalid_layout_change")
        fields = set(change)
        if fields == {"table_id", "cell", "value"}:
            table = _find(layout["tables"], "table_id", change["table_id"])
            cell = change["cell"]
            grid = table["grid"]
            if (not isinstance(cell, (tuple, list)) or len(cell) != 2
                    or not all(_index(index) for index in cell)):
                raise ValueError("invalid_cell_location")
            row, column = cell
            if row >= len(grid) or column >= len(grid[row]):
                raise ValueError("cell_outside_grid")
            if not _cell_value(change["value"]):
                raise ValueError("invalid_grid_cell")
            grid[row][column] = change["value"]
            return self._record_region(table)

        if fields not in ({"table_id", "updates"}, {"context_id", "updates"}):
            raise ValueError("invalid_layout_change")
        key, collection = ("table_id", "tables") if "table_id" in change else ("context_id", "contexts")
        identifier, updates = change[key], change["updates"]
        if not isinstance(identifier, str) or not identifier or not isinstance(updates, dict) or not updates:
            raise ValueError("invalid_layout_updates")
        if key in updates:
            raise ValueError("cannot_change_layout_record_id")
        items = layout[collection]
        item = next((record for record in items if record[key] == identifier), None)
        if item is None:
            if key == "table_id":
                raise ValueError(f"unknown_table_id: {identifier!r}")
            item = {key: identifier}
            items.append(item)
        item.update(updates)
        if key == "context_id":
            if not isinstance(item.get("text"), str):
                raise ValueError("invalid_context_text")
            relations = item.get("relations", [])
            if not isinstance(relations, list) or any(not isinstance(link, dict) for link in relations):
                raise ValueError("invalid_context_relations")
            for link in relations:
                _find(layout["tables"], "table_id", link.get("table_id"))
        else:
            _check_table_updates(item, updates)
            if item.get("continuation_of") is not None:
                _find(items, "table_id", item["continuation_of"])
        return self._record_region(item)

    def write_revision(self, changes, *, evidence, parent_version_id=None):
        """Apply evidence-backed changes and return the new version ID.

        A change selects a table and a zero-based cell with
        {table_id, cell: [row, column], value}, or patches an existing table
        or a context with {table_id|context_id, updates: {...}}. New contexts
        need text, page and bbox. Evidence selects a page and may include a bbox,
        table_id, context_id, or source_sha256. References resolve against the
        parent layout. Revision writes on this instance run in sequence:
        each implicit parent is the current version when its write begins.
        An explicit parent branches from that version and publishes the branch
        as current. Coordinate separate instances using the same directory externally.
        """
        with self._revision_lock:
            parent = self.current_version_id if parent_version_id is None else parent_version_id
            layout = self.read_layout(parent)
            if not isinstance(changes, (list, tuple)) or not changes:
                raise ValueError("layout_changes_required")
            if not evidence:
                raise ValueError("revision_evidence_required")
            self._check_evidence(evidence, layout)
            changed_regions = [self._apply_change(layout, change) for change in changes]
            revision = {
                "base_version_id": self.base_version_id, "parent_version_id": parent,
                "source_sha256": self.source_sha256, "changes": changes,
                "evidence": evidence, "changed_regions": changed_regions, "layout": layout,
            }
            data = _json_bytes(revision)
            version_id = sha256(data).hexdigest()
            path = self._revision_path(version_id)
            path.parent.mkdir(exist_ok=True)
            _write_bytes(path, data)
            _write_bytes(self._current_path, _json_bytes(version_id))
            return version_id

    def write_result(self, result, *, version_id=None, evidence=()):
        """Save a JSON result and bind it to the layout version actually used."""
        if not isinstance(result, dict):
            raise ValueError("result_object_required")
        version_id = self.current_version_id if version_id is None else version_id
        layout = self.read_layout(version_id)
        self._check_evidence(evidence, layout)
        envelope = {
            "source_sha256": self.source_sha256, "base_version_id": self.base_version_id,
            "version_id": version_id, "evidence": evidence, "result": result,
        }
        data = _json_bytes(envelope)
        _write_bytes(self._result_path, data)
        return json.loads(data)

    def read_result(self):
        """Read the saved result, or return None before a result is submitted."""
        try:
            envelope = _read_json(self._result_path)
        except FileNotFoundError:
            return None
        if (envelope["source_sha256"] != self.source_sha256
                or envelope["base_version_id"] != self.base_version_id):
            raise ValueError("result_source_mismatch")
        require_hash(envelope["version_id"], "version_id")
        self.read_version(envelope["version_id"])
        return envelope
