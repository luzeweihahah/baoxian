from baoxian_api.agent_runtime.numeric_table_model import iter_observations
import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pypdf import PdfWriter

from baoxian_api.agent_runtime.artifacts import TaskArtifacts
from baoxian_api.agent_runtime.numeric_tables import normalize_numeric_tables
from baoxian_api.numeric_pdf.compact_native import serialize_grid
from test_numeric_pdf_layout import table_pdf


def table(table_id, page, rows):
    grid = [
        [[cell, 1, 1] if isinstance(cell, str) else cell for cell in row]
        for row in rows
    ]
    xs = list(range(10, 11 + 20 * len(grid[0]), 20))
    ys = list(range(20, 21 + 10 * len(grid), 10))
    return {
        "table_id": table_id, "page": page, "grid": grid,
        "row_count": len(grid), "column_count": len(grid[0]),
        "x_edges": xs, "y_edges": ys, "bbox": [xs[0], ys[0], xs[-1], ys[-1]],
    }


def segment(segment_id, regions, *, conditions=None, measure=None, evidence=None):
    return {
        "id": segment_id,
        "conditions": {} if conditions is None else conditions,
        "measure": measure or {
            "quantity": "cash_value", "denominator": "annual_premium", "basis": 1000, "unit": "CNY",
        },
        "evidence": evidence or [{"page": 1}],
        "regions": regions,
    }


class NumericTableTests(unittest.TestCase):
    def artifacts(self, tables, *, contexts=(), pdf=None):
        if pdf is None:
            writer = PdfWriter()
            for _ in range(max(t["page"] for t in tables)):
                writer.add_blank_page(width=300, height=200)
            output = BytesIO()
            writer.write(output)
            pdf = output.getvalue()
        folder = Path(self.enterContext(TemporaryDirectory()))
        layout = {
            "schema": "mapping-input-v1", "source_sha256": hashlib.sha256(pdf).hexdigest(),
            "document_type": "cash_value", "document_version_id": "local-version",
            "tables": tables, "contexts": list(contexts),
        }
        return TaskArtifacts(pdf, layout, folder / "task")

    def test_serialized_continuation_placeholder_is_missing_until_repaired_from_pdf(self):
        left_cell = {"row_index": 0, "column_index": 0, "raw_text": "25"}
        native = {
            "table_id": "continued", "page_number": 1,
            "native_bounding_box": [30, 130, 230, 160], "row_count": 1, "column_count": 2,
            "column_edges_native": [30, 130, 230], "row_edges_native": [130, 160],
            "cells": [left_cell], "structure_status": "recovered_continuation",
            "tokens": [{"row_index": 0, "text": "25", "native_bounding_box": [45, 140, 65, 152]}],
        }
        continued = serialize_grid({**native, "fill_empty_from_continuation_axis": True})
        blank = serialize_grid({
            **native, "table_id": "regular",
            "native_bounding_box": [30, 40, 230, 70], "row_edges_native": [40, 70],
            "cells": [left_cell, {"row_index": 0, "column_index": 1, "raw_text": ""}],
        })
        self.assertEqual(continued["grid"][0][1], blank["grid"][0][1])
        self.assertEqual(continued["empty_cell_inference"], {
            "method": "inherited_continuation_axis", "count": 1,
        })
        task = self.artifacts([continued, blank], pdf=table_pdf())
        table_ids = ("continued", "regular")
        segments = [segment(table_id, [{
            "table_id": table_id, "mode": "cross", "columns": [1, 2],
            "row_axes": {"age": {"column": 0, "integer": True}},
        }]) for table_id in table_ids]
        base = normalize_numeric_tables(task, version_id=task.base_version_id, segments=segments)
        inferred, original = iter_observations(base)
        self.assertEqual((inferred["status"], inferred["raw"], inferred["value"]),
                         ("missing", None, None))
        self.assertEqual(inferred["source"], {
            "table_id": "continued", "page": 1, "row": 0, "column": 1,
            "bbox": [130, 130, 230, 160],
        })
        self.assertEqual(inferred["empty_cell_inference"], {"method": "inherited_continuation_axis"})
        self.assertEqual((original["status"], original["raw"], original["value"]), ("blank", "", None))
        self.assertNotIn("empty_cell_inference", original)
        self.assertEqual(task.read_region(1, original["source"]["bbox"])["text"], "")

        source = inferred["source"]
        evidence = {key: source[key] for key in ("page", "bbox", "table_id")}
        raw = task.read_region(source["page"], source["bbox"])["text"]
        self.assertEqual(raw, "12.50")
        revised = task.write_revision(
            [{"table_id": "continued", "cell": [0, 1], "value": [raw, 1, 1]}],
            evidence=[evidence],
        )
        self.assertEqual(task.read_table("continued", version_id=revised)["empty_cell_inference"],
                         continued["empty_cell_inference"])
        repaired = next(iter_observations(normalize_numeric_tables(task, version_id=revised, segments=segments)))
        self.assertEqual(repaired["source"], source)
        self.assertEqual((repaired["status"], repaired["raw"], repaired["value"]), ("value", "12.50", "12.50"))
        self.assertNotIn("empty_cell_inference", repaired)

    def test_batches_grid_intersections_with_exact_values_and_source(self):
        task = self.artifacts([table("left", 1, [
            ["Year/Age", "34", "35"], ["0", "0", "0"], ["2", " 3,491.50 ", "3638"],
        ])])
        result = normalize_numeric_tables(task, version_id=task.base_version_id, segments=[
            segment("male", [{
                "table_id": "left", "mode": "cross", "rows": [1, 3], "columns": [1, 3],
                "row_axes": {"policy_year": {"column": 0, "integer": True}},
                "column_axes": {"age": {"row": 0, "integer": True}},
            }], conditions={"sex": "male"}),
        ])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["source_sha256"], task.source_sha256)
        self.assertEqual(result["version_id"], task.base_version_id)
        self.assertEqual(result["document_type"], "cash_value")
        self.assertEqual(result["document_version_id"], "local-version")
        self.assertEqual([o["value"] for o in list(iter_observations(result))], ["0", "0", "3491.50", "3638"])
        observation = list(iter_observations(result))[2]
        self.assertEqual(observation["status"], "value")
        self.assertEqual(observation["raw"], " 3,491.50 ")
        self.assertEqual(observation["conditions"], {"policy_year": 2, "age": 34, "sex": "male"})
        self.assertEqual(observation["direction"], {"from": "annual_premium", "to": "cash_value"})
        self.assertEqual(observation["measure"]["basis"], 1000)
        self.assertEqual(observation["source"], {
            "table_id": "left", "page": 1, "row": 2, "column": 1, "bbox": [30, 40, 50, 50],
        })
        self.assertEqual(observation["axis_sources"]["age"]["row"], 0)
        self.assertEqual(observation["evidence"], [{"page": 1}])
        self.assertIsNone(task.read_result())

    def test_uses_selected_revision_and_inherited_header_without_moving_source_cells(self):
        task = self.artifacts([
            table("first", 1, [["Year/Age", "Age 30"], ["0", "0"], ["1", ""]]),
            table("second", 2, [["2", "312.5"], ["3", "315"]]),
            table("third", 3, [["Year/Age", "Age 30"], ["4", None], ["5", None]]),
        ])
        repaired = {"page": 3, "table_id": "third", "bbox": [30, 30, 50, 40]}
        selected = task.write_revision(
            [{"table_id": "third", "cell": [1, 1], "value": ["424", 1, 1]}], evidence=[repaired],
        )
        latest = task.write_revision(
            [{"table_id": "third", "cell": [1, 1], "value": ["999", 1, 1]}], evidence=[repaired],
        )
        axes = {
            "mode": "cross", "columns": [1, 2],
            "row_axes": {"policy_year": {"column": 0, "integer": True}},
            "column_axes": {"age": {"row": 0, "values": {"Age 30": 30}}},
        }
        result = normalize_numeric_tables(task, version_id=selected, segments=[
            segment("continued", [
                {**axes, "table_id": "first", "rows": [1, 3]},
                {**axes, "table_id": "second", "header": {"table_id": "first"}},
                {**axes, "table_id": "third", "exclude_rows": [0], "evidence": [repaired]},
            ], measure={
                "quantity": "cash_value", "denominator": "annual_premium",
                "basis": 10000, "unit": "CNY",
            }),
        ])
        observations = list(iter_observations(result))
        self.assertEqual(result["version_id"], selected)
        self.assertNotEqual(latest, selected)
        self.assertEqual(task.current_version_id, latest)
        self.assertEqual([o["status"] for o in observations],
                         ["value", "blank", "value", "value", "value", "missing"])
        self.assertEqual([o["source"]["page"] for o in observations], [1, 1, 2, 2, 3, 3])
        self.assertEqual([o["conditions"]["policy_year"] for o in observations], list(range(6)))
        self.assertEqual({o["conditions"]["age"] for o in observations}, {30})
        self.assertEqual({o["segment"] for o in observations}, {"continued"})
        self.assertEqual({o["measure"]["basis"] for o in observations}, {10000})
        self.assertEqual(observations[2]["axis_sources"]["age"]["table_id"], "first")
        self.assertEqual(observations[2]["source"]["row"], 0)
        self.assertEqual(observations[2]["region_index"], 1)
        regions = result["segments"][0]["regions"]
        self.assertEqual([region["table_id"] for region in regions], ["first", "second", "third"])
        self.assertEqual(regions[1]["header"], {"table_id": "first", "column_start": 1})
        self.assertEqual(regions[2]["exclude_rows"], [0])
        self.assertEqual([source["page"] for source in result["physical_tables"]], [1, 2, 3])
        self.assertEqual(observations[4]["value"], "424")
        self.assertIn(repaired, observations[4]["evidence"])
        self.assertIsNone(observations[5]["raw"])

    def test_enumerated_rows_keep_a_scoped_conflict_and_confirm_other_values(self):
        task = self.artifacts([table("rate", 1, [
            ["Age", "Sex", "Payment", "Amount"],
            ["34", "Female", "3 pay", "7542.5"],
            ["35", "Female", "3 pay", "7721"],
            ["60", "Male", "3 pay", "-"],
        ])])
        conflict = {"page": 1, "bbox": [20, 5, 140, 15]}
        result = normalize_numeric_tables(task, version_id=task.base_version_id, segments=[
            segment("reverse", [{
                "table_id": "rate", "mode": "enumerated", "rows": [1, 4], "columns": [3, 4],
                "row_axes": {
                    "age": {"column": 0, "integer": True},
                    "sex": {"column": 1, "values": {"Female": "female", "Male": "male"}},
                    "payment_years": {"column": 2, "values": {"3 pay": 3}},
                },
            }], measure={
                "quantity": "sum_assured", "denominator": "annual_premium",
                "basis": 10000, "unit": "CNY",
            }) | {"not_applicable": ["-"]},
        ], unresolved=[{
            "table_id": "rate", "rows": [2, 3], "columns": [3, 4],
            "reason": "conflicting sex labels", "unknown_conditions": ["sex"],
            "candidates": ["female", "male"], "evidence": [conflict],
        }])
        self.assertEqual(result["status"], "partial")
        first, second, third = list(iter_observations(result))
        self.assertEqual(first["conditions"], {"age": 34, "sex": "female", "payment_years": 3})
        self.assertEqual(first["direction"], {"from": "annual_premium", "to": "sum_assured"})
        self.assertEqual(first["value"], "7542.5")
        self.assertEqual(second["conditions"], {"age": 35, "payment_years": 3})
        self.assertEqual(second["status"], "unresolved")
        self.assertEqual(second["raw"], "7721")
        self.assertIsNone(second["value"])
        self.assertEqual(second["candidates"], ["female", "male"])
        self.assertIn(conflict, second["evidence"])
        self.assertEqual(third["status"], "not_applicable")
        self.assertEqual(third["raw"], "-")
        self.assertEqual(result["unresolved"][0]["page"], 1)
        self.assertEqual(result["unresolved"][0]["rows"], [2, 3])

    def test_column_axes_follow_merged_headers_and_accept_explicit_column_conditions(self):
        task = self.artifacts([table("rate", 1, [
            ["Payment", ["3 pay", 1, 2], -1],
            ["Age", "Male", "Female"],
            ["35", "16502.8", "16502.9"],
        ])])
        result = normalize_numeric_tables(task, version_id=task.base_version_id, segments=[
            segment("forward", [{
                "table_id": "rate", "mode": "cross", "rows": [2, 3], "columns": [1, 3],
                "row_axes": {"age": {"column": 0, "integer": True}},
                "column_axes": {
                    "payment_years": {"row": 0, "values": {"3 pay": 3}},
                    "sex": {"row": 1, "values": {"Male": "male", "Female": "female"}},
                },
                "column_conditions": {"rate_class": ["a", "b"]},
            }], measure={
                "quantity": "annual_premium", "denominator": "sum_assured", "basis": 100, "unit": "CNY",
            }),
        ])
        male, female = list(iter_observations(result))
        self.assertEqual(female["conditions"], {"age": 35, "payment_years": 3, "sex": "female",
                                                "rate_class": "b"})
        self.assertEqual(male["conditions"]["rate_class"], "a")
        self.assertEqual(female["axis_sources"]["payment_years"], {
            "table_id": "rate", "page": 1, "row": 0, "column": 1,
            "bbox": [30, 20, 70, 30], "raw": "3 pay",
            "covered_cell": {"table_id": "rate", "page": 1, "row": 0, "column": 2,
                             "bbox": [50, 20, 70, 30]},
        })
        self.assertEqual(female["direction"], {"from": "sum_assured", "to": "annual_premium"})
        self.assertEqual(female["value"], "16502.9")

    def test_same_physical_grid_can_hold_distinct_segments_with_different_source_columns(self):
        task = self.artifacts([table("wide", 1, [
            ["Year/Age", "17", "Year/Age", "17"],
            ["1", "591", "1", "590"],
        ])], contexts=[{
            "context_id": "left-and-right", "page": 1, "bbox": [10, 5, 90, 18],
            "text": "Sex: male / Sex: female",
        }])
        evidence = [{"page": 1, "context_id": "left-and-right"}]
        result = normalize_numeric_tables(task, version_id=task.base_version_id, segments=[
            segment(sex, [{
                "table_id": "wide", "mode": "cross", "rows": [1, 2], "columns": [col, col + 1],
                "row_axes": {"policy_year": {"column": col - 1, "integer": True}},
                "column_axes": {"age": {"row": 0, "integer": True}},
            }], conditions={"sex": sex}, evidence=evidence)
            for sex, col in [("male", 1), ("female", 3)]
        ])
        male, female = list(iter_observations(result))
        self.assertEqual((male["value"], female["value"]), ("591", "590"))
        self.assertEqual((male["source"]["column"], female["source"]["column"]), (1, 3))
        self.assertEqual([o["conditions"]["sex"] for o in (male, female)], ["male", "female"])
        self.assertNotEqual(male["segment"], female["segment"])
        self.assertEqual(female["evidence"], evidence)
        self.assertEqual(result["contexts"], [{
            "context_id": "left-and-right", "page": 1, "bbox": [10, 5, 90, 18],
            "text": "Sex: male / Sex: female",
        }])
        self.assertEqual(len(result["physical_tables"]), 1)
        for observation, scope, column in zip(list(iter_observations(result)), result["segments"], [1, 3]):
            region = scope["regions"][observation["region_index"]]
            self.assertEqual(region["columns"], [column, column + 1])
            self.assertEqual(scope["measure"], observation["measure"])
            self.assertEqual(scope["evidence"], evidence)

        task.write_result(result, version_id=task.base_version_id)
        self.assertEqual(task.read_result()["result"], result)

    def test_absolute_amount_needs_an_explicit_basis_distinct_from_an_unknown_basis(self):
        task = self.artifacts([table("cash", 1, [["42.00"]])])
        region = {"table_id": "cash", "mode": "enumerated"}
        measure = {"quantity": "cash_value", "denominator": None, "basis": None, "unit": "CNY"}
        result = normalize_numeric_tables(task, version_id=task.base_version_id,
                                          segments=[segment("cash", [region], measure=measure)])
        observation, = list(iter_observations(result))
        self.assertEqual(observation["measure"], measure)
        self.assertEqual(observation["direction"], {"from": None, "to": "cash_value"})
        self.assertEqual(observation["value"], "42.00")
        for incomplete in [
            {"quantity": "cash_value", "unit": "CNY"},
            measure | {"basis": 1000},
            measure | {"denominator": "annual_premium"},
        ]:
            with self.subTest(measure=incomplete), self.assertRaisesRegex(ValueError, "invalid_measure"):
                normalize_numeric_tables(task, version_id=task.base_version_id,
                                         segments=[segment("cash", [region], measure=incomplete)])

    def test_unreadable_labels_and_values_remain_unresolved(self):
        task = self.artifacts([table("rate", 1, [
            ["Age", "34", "35", "?"], ["1", "１２．２０", "1,00", "0"],
        ])])
        result = normalize_numeric_tables(task, version_id=task.base_version_id, segments=[
            segment("rate", [{
                "table_id": "rate", "mode": "cross", "rows": [1, 2], "columns": [1, 4],
                "column_axes": {"age": {"row": 0, "integer": True}},
            }]),
        ])
        self.assertEqual([o["value"] for o in list(iter_observations(result))], ["12.20", None, None])
        self.assertEqual([o["raw"] for o in list(iter_observations(result))], ["１２．２０", "1,00", "0"])
        self.assertEqual([o["reason"] for o in result["unresolved"]], ["unreadable_value", "unbound_axis"])
        self.assertEqual(result["status"], "partial")

    def test_only_unresolved_scope_is_valid_and_unknown_references_are_rejected(self):
        task = self.artifacts([table("rate", 1, [["Age", "34"], ["1", "42"]])])
        scope = {"table_id": "rate", "reason": "unknown unit", "candidates": [100, 1000],
                 "evidence": [{"page": 1, "table_id": "rate"}]}
        result = normalize_numeric_tables(task, version_id=task.base_version_id,
                                          segments=[], unresolved=[scope])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(list(iter_observations(result)), [])
        self.assertEqual(result["segments"], [])
        self.assertEqual(result["physical_tables"][0]["table_id"], "rate")
        self.assertEqual(result["unresolved"][0]["candidates"], [100, 1000])

        region = {"table_id": "rate", "mode": "enumerated", "rows": [1, 2], "columns": [1, 2]}
        for update, error in [
            ({"columns": [0, 2]}, "enumerated_value_column_required"),
            ({"rows": [1, 3]}, "invalid_row_range"),
            ({"header": {"table_id": "absent"}}, "unknown_table_id"),
            ({"evidence": [{"page": 1, "context_id": "absent"}]}, "unknown_context_id"),
        ]:
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, error):
                normalize_numeric_tables(task, version_id=task.base_version_id,
                                         segments=[segment("rate", [region | update])])
        with self.assertRaisesRegex(ValueError, "unknown_version_id"):
            normalize_numeric_tables(task, version_id="0" * 64, segments=[segment("rate", [region])])
