"""Run CPU OCR over the audited PNGs and write OCR-01's engine-track records."""

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import platform
import runpy
import sys
from time import perf_counter


REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "apps/backend-python"
EVAL = runpy.run_path(str(Path(__file__).with_name("association-ocr-eval.py")))
PADDLE_MODELS = ("PP-OCRv6_small_det", "PP-OCRv6_small_rec")


def version(package):
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def paddle_engine(root):
    import numpy as np
    from paddleocr import PaddleOCR

    directories = [root / f"{name}_infer" for name in PADDLE_MODELS]
    weights = {}
    for directory in directories:
        for file in ("inference.json", "inference.pdiparams", "inference.yml"):
            path = directory / file
            weights[f"{directory.name}/{file}"] = EVAL["sha256"](path)
    engine = PaddleOCR(
        text_detection_model_name=PADDLE_MODELS[0], text_detection_model_dir=str(directories[0]),
        text_recognition_model_name=PADDLE_MODELS[1], text_recognition_model_dir=str(directories[1]),
        use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
        text_rec_score_thresh=0.0, device="cpu", cpu_threads=2, enable_mkldnn=False,
    )

    def predict(image):
        bgr = np.asarray(image)[:, :, ::-1].copy()
        result, = engine.predict(bgr)
        return zip(result["rec_polys"], result["rec_texts"], result["rec_scores"], strict=True)

    return predict, {"weights": weights, "paddlepaddle": version("paddlepaddle"),
                     "paddlex": version("paddlex")}


def rapid_engine(root):
    sys.path.insert(0, str(BACKEND))
    from baoxian_api.numeric_pdf.ocr import get_engine

    os.environ["BAOXIAN_OCR_MODEL_DIR"] = str(root)
    engine = get_engine()
    return lambda image: engine(image)[0], engine.evidence


def pixel_blocks(rows, size):
    blocks = []
    for polygon, text, confidence in rows:
        xs, ys = zip(*polygon)
        bbox = [max(0, min(xs)), max(0, min(ys)), min(size[0], max(xs)), min(size[1], max(ys))]
        if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            continue
        blocks.append({"text": text, "bbox": list(map(float, bbox)), "confidence": float(confidence),
                       "polygon": [[float(x), float(y)] for x, y in polygon]})
    return blocks


def measure(args):
    from PIL import Image
    import psutil

    manifest = EVAL["load_manifest"](args.manifest)
    EVAL["verify_images"](args.manifest, args.retained_root)
    models = ("PP-OCRv6 small det/rec + PP-OCRv4 mobile cls" if args.engine == "rapidocr"
              else "PP-OCRv6 small det/rec")
    evidence = {"name": args.engine, "version": version(args.engine), "model": models,
                "device": "cpu", "weights": {}, "python": platform.python_version(),
                "platform": platform.platform(), "cpu_threads": 2,
                "rss_measurement": "process peak working set" if os.name == "nt" else "sampled peak RSS"}
    runner = rapid_engine if args.engine == "rapidocr" else paddle_engine
    process = psutil.Process()
    peak_rss = 0
    rows = []
    start_error = args.unavailable_reason
    predict = None
    for page in manifest["pages"]:
        record = {"page_id": page["page_id"], "image_sha256": page["image_sha256"]}
        rows.append(record)
        if start_error:
            record.update(status="engine_unavailable", error=start_error)
            continue
        root = args.retained_root if page["group"] == "retained" else args.manifest.parent
        data = (root / page["image"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != page["image_sha256"]:
            raise ValueError(f"image_sha256 mismatch: {page['page_id']}")
        with Image.open(io.BytesIO(data)) as source:
            image = source.convert("RGB")
        phase = "cold" if predict is None else "warm"
        started = perf_counter()
        if predict is None:
            try:
                predict, metadata = runner(args.model_dir)
                evidence.update(metadata)
            except Exception as exc:
                start_error = f"{type(exc).__name__}: {exc}"
                record.update(status="engine_unavailable", error=start_error)
                continue
        try:
            blocks = pixel_blocks(predict(image), image.size)
            if blocks:
                record.update(status="ok", result={"text_blocks": blocks})
            else:
                record.update(status="unreadable", error="no nondegenerate OCR boxes")
        except Exception as exc:
            record.update(status="error", error=f"{type(exc).__name__}: {exc}")
        memory = process.memory_info()
        peak_rss = max(peak_rss, getattr(memory, "peak_wset", memory.rss))
        record.update(phase=phase, elapsed_ms=(perf_counter() - started) * 1000,
                      peak_rss_bytes=peak_rss)
        print(f"{record['page_id']} {record['status']} {record['elapsed_ms']:.0f} ms", file=sys.stderr)
    return {"schema": "association-ocr-run-v1",
            "run_id": f"{args.engine}-cpu-cp{sys.version_info.major}{sys.version_info.minor}",
            "kind": "measurement", "track": "engine", "engine": evidence, "pages": rows,
            "manifest_sha256": EVAL["sha256"](args.manifest)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("rapidocr", "paddleocr"), required=True)
    parser.add_argument("--manifest", type=Path, default=EVAL["FIXTURES"] / "manifest.json")
    parser.add_argument("--retained-root", type=Path, required=True)
    setup = parser.add_mutually_exclusive_group(required=True)
    setup.add_argument("--model-dir", type=Path)
    setup.add_argument("--unavailable-reason")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = measure(args)
    args.out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
