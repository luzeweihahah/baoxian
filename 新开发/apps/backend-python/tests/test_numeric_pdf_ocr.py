import hashlib
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from baoxian_api.numeric_pdf import ocr
from baoxian_api.numeric_pdf.image_pdf import image_pdf
from baoxian_api.numeric_pdf.text_document import parse_text_document


class LocalOcrTests(unittest.TestCase):
    def setUp(self):
        ocr.get_engine.cache_clear()
        self.addCleanup(ocr.get_engine.cache_clear)

    def test_scanned_brochure_marks_standalone_titles_and_preserves_source(self):
        image = Image.new("RGB", (500, 500), "white")
        body = image_pdf([image, image], 180)

        lines_by_page = [
            [(40, 30, 220, "（本目录仅供查阅之用）"), (40, 80, 105, "合同概要：")],
            [(40, 35, 105, "合同概要："), (40, 55, 280, "这里是说明书的正文。"),
             (40, 85, 105, "保障范围："), (40, 105, 90, "保险期间："),
             (95, 105, 280, "本合同的期限见保单。"),
             (40, 125, 190, "条款内容以合同为准。")],
        ]
        predictions = [
            ([([[x, y], [right, y], [right, y + 10], [x, y + 10]], line, .95)
              for x, y, right, line in lines], [.1])
            for lines in lines_by_page
        ]
        engine = Mock(spec=["evidence"], side_effect=predictions)
        engine.evidence = {}
        # Prose-only fixture. Raster-grid detection has its own OpenCV tests.
        with (
            patch.object(ocr, "get_engine", return_value=engine),
            patch.object(ocr, "render_page", return_value=image),
            patch("baoxian_api.numeric_pdf.native.extract_raster_tables", return_value=[]),
        ):
            layout = parse_text_document(body, 1, "brochure", hashlib.sha256(body).hexdigest())

        self.assertEqual([(s["heading"], s["page_start"]) for s in layout["sections"]],
                         [("合同概要：", 2), ("保障范围：", 2)])
        first, second = layout["sections"]
        first_id, second_id = first["section_id"], second["section_id"]
        ocr_blocks = [b for b in layout["blocks"] if b["extraction_method"] == "rapidocr_onnx_cpu"]
        self.assertEqual([b["raw_text"] for b in ocr_blocks if b["block_type"] == "heading"],
                         ["合同概要：", "保障范围："])
        for block in ocr_blocks:
            if block["page_number"] == 1:
                self.assertEqual(block["semantic_role"], "table_of_contents")
                self.assertIsNone(block["parent_section_id"])

        by_text = {b["raw_text"]: b for b in ocr_blocks if b["page_number"] == 2}
        self.assertEqual(by_text["保险期间："]["block_type"], "paragraph")
        chunks_by_block = {
            span["block_id"]: (chunk, span)
            for chunk in layout["chunks"]
            for span in chunk["source_spans"]
        }
        for text, section_id in [
            ("合同概要：", first_id), ("这里是说明书的正文。", first_id),
            ("保障范围：", second_id), ("保险期间：", second_id),
            ("本合同的期限见保单。", second_id), ("条款内容以合同为准。", second_id),
        ]:
            block = by_text[text]
            chunk, span = chunks_by_block[block["block_id"]]
            self.assertEqual(block["parent_section_id"], section_id)
            self.assertEqual(chunk["section_id"], section_id)
            self.assertEqual(chunk["page_number"], 2)
            self.assertEqual(span["original_reference"], block["original_reference"])

        for text, y in [("合同概要：", 35), ("保障范围：", 85)]:
            heading = by_text[text]
            reference = heading["original_reference"]
            self.assertEqual(reference["render_pixel_bbox"], [40, y, 105, y + 10])
            self.assertEqual(reference["render_polygon"],
                             [[40, y], [105, y], [105, y + 10], [40, y + 10]])
            self.assertEqual(reference["page_number"], 2)
            self.assertEqual(heading["extraction_confidence"], .95)

    def test_missing_or_modified_weights_fail_before_inference(self):
        with tempfile.TemporaryDirectory() as model_dir, patch.dict(
            os.environ, {"BAOXIAN_OCR_MODEL_DIR": model_dir}
        ), patch.dict("sys.modules", {
            "onnxruntime": SimpleNamespace(),
            "rapidocr": SimpleNamespace(RapidOCR=lambda **_: self.fail("invalid weights reached the engine")),
        }):
            with self.assertRaisesRegex(RuntimeError, "ocr_model_missing"):
                ocr.get_engine()
            Path(model_dir, "PP-OCRv6_det_small.onnx").write_bytes(b"wrong model")
            with self.assertRaisesRegex(RuntimeError, "ocr_model_hash_mismatch"):
                ocr.get_engine()

    def test_page_keeps_source_coordinates_and_engine_evidence(self):
        image = Image.new("RGB", (200, 100))
        polygon = [[20, 10], [50, 10], [50, 30], [20, 30]]
        page = SimpleNamespace(width=100, height=50, bbox=[10, 20, 110, 70], page_number=1)
        info = {"native_to_standard": [1, 0, 0, 1, 0, 0], "review_reasons": []}
        config = SimpleNamespace(ocr_mode="force", ocr_dpi=300, extract_tables=False)
        engine = Mock(return_value=([(polygon, "0.01", .82)], [.1]))
        engine.evidence = {"name": "rapidocr", "weights": {"det.onnx": "a" * 64}}
        with patch.object(ocr, "get_engine", return_value=engine), patch.object(
            ocr, "render_page", return_value=image
        ):
            blocks, _, details = ocr.recognize_page(None, page, info, config, "parse-key")
        self.assertEqual(blocks[0]["native_bounding_box"], [20, 25, 35, 35])
        self.assertEqual(blocks[0]["original_reference"]["render_polygon"], polygon)
        self.assertEqual(blocks[0]["extraction_confidence"], .82)
        self.assertEqual(details["engine_evidence"], engine.evidence)

    @unittest.skipUnless(os.environ.get("BAOXIAN_OCR_MODEL_DIR"), "local OCR models not configured")
    def test_scanned_text_pdf_runs_the_pinned_cpu_models(self):
        image = Image.new("RGB", (500, 140), "white")
        ImageDraw.Draw(image).text((32, 40), "LOCAL OCR 12345", fill="black", font_size=36)
        pdf = io.BytesIO()
        image.save(pdf, format="PDF")
        body = pdf.getvalue()
        layout = parse_text_document(body, 1, "clause", hashlib.sha256(body).hexdigest())

        self.assertEqual(layout["schema"], "document-content-v1")
        page = layout["pages"][0]
        self.assertEqual(page["route"], "ocr")
        self.assertEqual(page["ocr"]["engine_evidence"]["device"], "cpu")
        self.assertEqual(len(page["ocr"]["engine_evidence"]["weights"]), 3)
        blocks = [block for block in layout["blocks"] if block["extraction_method"] == "rapidocr_onnx_cpu"]
        self.assertTrue(any("12345" in block["raw_text"] for block in blocks))
        self.assertTrue(all(block["original_reference"]["render_polygon"] for block in blocks))
