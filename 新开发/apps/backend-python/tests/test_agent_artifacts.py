from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import Barrier, BrokenBarrierError
import unittest

from pypdf import PdfReader, PdfWriter

from baoxian_api.agent_runtime.artifacts import TaskArtifacts
from baoxian_api.numeric_pdf.compact_native import extract_mapping_input
from test_numeric_pdf_layout import table_pdf


class TaskArtifactsTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pdf = table_pdf()
        self.layout = extract_mapping_input(self.pdf, "test-document", "cash_value")
        self.table_id = self.layout["tables"][0]["table_id"]

    def test_binds_matching_pdf_and_reads_table_and_native_regions(self):
        wrong = {**self.layout, "source_sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "file_hash_mismatch"):
            TaskArtifacts(self.pdf, wrong, self.folder / "wrong")
        self.assertFalse((self.folder / "wrong").exists())

        pdf_path = self.folder / "source.pdf"
        layout_path = self.folder / "layout.json"
        pdf_path.write_bytes(self.pdf)
        layout_path.write_text(json.dumps(self.layout), encoding="utf-8")
        task = TaskArtifacts(pdf_path, layout_path, self.folder / "task")
        self.assertEqual(task.source_sha256, hashlib.sha256(self.pdf).hexdigest())
        self.assertEqual(task.read_layout(task.base_version_id), self.layout)

        whole = task.read_table(self.table_id)
        self.assertEqual(whole["bbox"], self.layout["tables"][0]["bbox"])
        selected = task.read_table(self.table_id, rows=(1, 2), columns=(1, 2))
        self.assertEqual(selected["grid_origin"], [1, 1])
        self.assertEqual(selected["grid"], [[["12.50", 1, 1]]])
        self.assertEqual(selected["x_edges"], whole["x_edges"][1:3])
        original = task.read_region(1)
        self.assertIn("Numeric table", original["text"])
        self.assertEqual(original["source_sha256"], task.source_sha256)
        value = task.read_region(1, selected["bbox"])
        self.assertEqual(value["text"], "12.50")
        self.assertEqual(value["words"][0]["text"], "12.50")
        x0, top, x1, bottom = value["words"][0]["bbox"]
        self.assertTrue(130 < x0 < x1 < 230 and 130 < top < bottom < 160)
        for bbox in ([20, 20, 10, 40], [0, 0, 400, 100], [True, 1, 2, 3]):
            with self.subTest(bbox=bbox), self.assertRaises(ValueError):
                task.read_region(1, bbox)
        with self.assertRaises(ValueError):
            task.read_region(2)
        with self.assertRaises(ValueError):
            task.read_table(self.table_id, rows=(0, 4))
        with self.assertRaises(ValueError):
            task.read_table("unknown")

    def test_extracts_using_native_coordinates_on_rotated_second_page(self):
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        page = PdfReader(BytesIO(self.pdf)).pages[0]
        writer.add_page(page.rotate(90))
        body = BytesIO()
        writer.write(body)
        pdf = body.getvalue()
        layout = extract_mapping_input(pdf, "rotated-document", "cash_value")
        task = TaskArtifacts(pdf, layout, self.folder / "task")

        original = task.read_region(2)
        self.assertEqual(original["bbox"], [0, 0, 200, 300])
        self.assertEqual(layout["pages"][1]["rotation"], 90)
        self.assertEqual(task.read_region(1)["words"], [])
        amount = next(word for word in original["words"] if word["text"] == "12.50")
        selected = task.read_region(2, amount["bbox"])
        self.assertEqual(selected["words"], [amount])
        self.assertEqual(selected["bbox"], amount["bbox"])

    def test_revises_a_missing_cell_and_context_using_pdf_evidence(self):
        layout = self.layout
        layout["tables"][0]["grid"][1][1] = None
        wrong_relation = [{"table_id": self.table_id, "position": "after"}]
        layout["contexts"][0]["relations"] = wrong_relation
        task_dir = self.folder / "task"
        task = TaskArtifacts(self.pdf, layout, task_dir)
        selected = task.read_table(self.table_id, rows=[1, 2], columns=[1, 2])
        region = task.read_region(1, selected["bbox"])
        cell_ref = {"page": 1, "bbox": region["bbox"], "table_id": self.table_id}
        cell_change = {"table_id": self.table_id, "cell": [1, 1],
                       "value": [region["text"], 1, 1]}
        first = task.write_revision([cell_change], evidence=[cell_ref])
        self.assertEqual(task.read_table(self.table_id)["grid"][1][1], ["12.50", 1, 1])
        self.assertIsNone(task.read_layout(task.base_version_id)["tables"][0]["grid"][1][1])

        context = layout["contexts"][0]
        label = task.read_region(context["page"], context["bbox"])
        self.assertEqual(label["text"], "Numeric table")
        context_change = {"context_id": context["context_id"],
                          "updates": {"relations": [{"table_id": self.table_id, "position": "before"}]}}
        second = task.write_revision([context_change], parent_version_id=first,
                                     evidence=[{"page": 1, "bbox": label["bbox"]}])
        reopened = TaskArtifacts(self.pdf, layout, task_dir)
        self.assertEqual(reopened.current_version_id, second)
        chain = reopened.version_chain(second)
        self.assertEqual([v["version_id"] for v in chain], [task.base_version_id, first, second])
        self.assertEqual(chain[1]["evidence"], [cell_ref])
        self.assertEqual(chain[-1]["parent_version_id"], first)
        self.assertEqual(chain[-1]["base_version_id"], task.base_version_id)
        self.assertEqual(chain[-1]["source_sha256"], task.source_sha256)
        self.assertEqual(chain[-1]["changed_regions"], [{"page": 1, "bbox": context["bbox"]}])
        self.assertEqual(reopened.read_layout()["contexts"][0]["relations"],
                         context_change["updates"]["relations"])
        self.assertEqual(reopened.read_table(self.table_id)["grid"][1][1], ["12.50", 1, 1])
        self.assertEqual(reopened.read_layout(first)["contexts"][0]["relations"], wrong_relation)
        self.assertEqual(reopened.read_table(self.table_id)["bbox"], layout["tables"][0]["bbox"])

        for evidence in ([], [{"page": 2}], [{"page": 1, "table_id": "unknown"}]):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                reopened.write_revision([cell_change], evidence=evidence)
        with self.assertRaises(ValueError):
            reopened.write_revision([{**cell_change, "cell": [100, 1]}], evidence=[cell_ref])
        with self.assertRaisesRegex(ValueError, "invalid_table_grid"):
            reopened.write_revision([{"table_id": self.table_id, "updates": {"grid": [[]]}}],
                                    evidence=[cell_ref])
        with self.assertRaisesRegex(ValueError, "unknown_table_id"):
            reopened.write_revision(
                [{"context_id": context["context_id"],
                  "updates": {"relations": [{"table_id": "unknown"}]}}],
                evidence=[cell_ref],
            )
        with self.assertRaises(ValueError):
            reopened.write_revision([cell_change], evidence=[cell_ref], parent_version_id="../base-layout")
        with self.assertRaises(ValueError):
            TaskArtifacts(self.pdf, {**layout, "document_version_id": "other"}, task_dir)
        self.assertEqual(reopened.current_version_id, second)

    def test_reads_back_partial_result_with_actual_revision_and_evidence(self):
        task_dir = self.folder / "task"
        task = TaskArtifacts(self.pdf, self.layout, task_dir)
        table = task.read_table(self.table_id)
        evidence = {"page": table["page"], "bbox": table["bbox"], "table_id": self.table_id}
        first = task.write_revision(
            [{"table_id": self.table_id, "cell": [1, 1], "value": ["12.50", 1, 1]}],
            evidence=[evidence],
        )
        second = task.write_revision(
            [{"table_id": self.table_id, "cell": [2, 1], "value": None}],
            evidence=[evidence],
        )
        self.assertNotEqual(first, second)
        self.assertIsNone(task.read_result())
        payload = {
            "status": "partial",
            "observations": [{"raw_value": "12.50", "cell": [1, 1], "evidence": evidence}],
            "unresolved": [{"cell": [2, 1], "candidates": ["blank", "not applicable"],
                            "evidence": evidence}],
        }
        written = task.write_result(payload, version_id=first, evidence=[evidence])
        reopened = TaskArtifacts(self.pdf, self.layout, task_dir)
        readback = reopened.read_result()
        self.assertEqual(readback, written)
        self.assertEqual(readback["result"], payload)
        self.assertEqual(readback["version_id"], first)
        self.assertEqual(readback["base_version_id"], task.base_version_id)
        self.assertEqual(readback["source_sha256"], task.source_sha256)
        self.assertEqual(readback["evidence"], [evidence])
        self.assertEqual(reopened.current_version_id, second)
        self.assertEqual(reopened.read_table(self.table_id, version_id=first)["grid"][2][1],
                         ["16.25", 1, 1])
        with self.assertRaises(ValueError):
            task.write_result(payload, version_id="0" * 64)
        with self.assertRaises(ValueError):
            task.write_result(payload, evidence=[{**evidence, "source_sha256": "0" * 64}])
        self.assertEqual(reopened.read_result(), written)

    def test_writes_and_reopens_revision_beyond_windows_max_path(self):
        if os.name == "nt":
            self.addCleanup(shutil.rmtree, "\\\\?\\" + str(self.folder))
        revision_suffix = Path("revisions") / ("0" * 64 + ".json")
        padding = max(1, 264 - len(str(self.folder / "task-" / revision_suffix)))
        relative = Path("task-" + "x" * padding)
        absolute = self.folder / relative
        self.assertGreaterEqual(len(str(absolute / revision_suffix)), 264)

        task = TaskArtifacts(self.pdf, self.layout, absolute)
        evidence = [{"page": 1, "table_id": self.table_id}]
        version = task.write_revision(
            [{"table_id": self.table_id, "cell": [1, 1], "value": ["12.50", 1, 1]}],
            evidence=evidence,
        )
        stored = task.write_result({"status": "complete"}, version_id=version, evidence=evidence)
        with chdir(self.folder):
            reopened = TaskArtifacts(self.pdf, self.layout, relative)
            self.assertEqual(reopened.current_version_id, version)
            self.assertEqual(reopened.read_version(version)["evidence"], evidence)
            self.assertEqual(reopened.read_table(self.table_id)["grid"][1][1], ["12.50", 1, 1])
            self.assertEqual(reopened.read_result(), stored)

    def test_concurrent_implicit_revisions_build_on_the_latest_version(self):
        shared_base_reads = Barrier(2)

        class InterleavedTaskArtifacts(TaskArtifacts):
            def read_layout(self, version_id=None):
                layout = super().read_layout(version_id)
                if version_id == self.base_version_id:
                    try:
                        shared_base_reads.wait(timeout=2)
                    except BrokenBarrierError:
                        # A serialized second writer cannot read this base.
                        pass
                return layout

        self.layout["tables"][0]["grid"][1] = [None, None]
        task = InterleavedTaskArtifacts(self.pdf, self.layout, self.folder / "task")
        evidence = [{"page": 1, "table_id": self.table_id}]
        changes = [
            {"table_id": self.table_id, "cell": [1, column], "value": [text, 1, 1]}
            for column, text in enumerate(("25", "12.50"))
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(task.write_revision, [change], evidence=evidence) for change in changes]
            versions = {write.result(timeout=10) for write in writes}

        chain = [entry["version_id"] for entry in task.version_chain()]
        self.assertEqual(chain[0], task.base_version_id)
        self.assertEqual(len(chain), 3)
        self.assertEqual(set(chain[1:]), versions)
        self.assertEqual(task.read_table(self.table_id)["grid"][1], [["25", 1, 1], ["12.50", 1, 1]])

        branch = task.write_revision(
            [{"table_id": self.table_id, "cell": [1, 0], "value": ["26", 1, 1]}],
            evidence=evidence, parent_version_id=task.base_version_id,
        )
        self.assertEqual([entry["version_id"] for entry in task.version_chain()],
                         [task.base_version_id, branch])
        self.assertEqual(task.read_table(self.table_id)["grid"][1], [["26", 1, 1], None])
        self.assertEqual(task.read_table(self.table_id, version_id=chain[-1])["grid"][1],
                         [["25", 1, 1], ["12.50", 1, 1]])
