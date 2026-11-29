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
from baoxian_api.numeric_pdf.text_document import parse_text_document


class LocalOcrTests(unittest.TestCase):
    def tearDown(self):
        ocr.get_engine.cache_clear()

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
