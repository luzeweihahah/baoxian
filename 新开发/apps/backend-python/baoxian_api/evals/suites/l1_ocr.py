"""Replay the original association OCR scorer and its two independent tracks."""

from runpy import run_path

from ..models import CaseStatus, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, SideEffectDeclaration
from . import BACKEND, FIXTURES, READ_MODES


SCORER = BACKEND.parents[1] / "scripts" / "association-ocr-eval.py"
MANIFEST = FIXTURES / "association_ocr_eval" / "manifest.json"
REPLAYS = tuple(MANIFEST.with_name(f"{name}-replay.json") for name in ("controlled", "engine"))


def register(registry):
    registry.register(
        EvalSuiteSpec("l1_ocr", READ_MODES, (ModelMode.REPLAY,),
                      side_effects=SideEffectDeclaration(reads=("association OCR manifest and replays",)),
                      tags=("l1", "ocr")),
        [EvalCase(split, tags=(split,), input_files=(SCORER, MANIFEST, *REPLAYS))
         for split in ("all", "development", "holdout")],
        execute,
    )


def execute(case, context):
    score = run_path(str(SCORER))["score"]
    report = score(MANIFEST, REPLAYS, case.case_id)
    metrics = {}
    for run in report["runs"]:
        summary = run["summary"]
        cer = summary["text"]["cer"]
        scores = {
            "character_accuracy": None if cer is None else 1 - cer,
            "numeric_exact_over_expected": summary["numeric"]["exact_over_expected"],
            "numeric_precision_with_extras": summary["numeric"]["precision_with_extras"],
            "structure_accuracy": summary["structure"]["accuracy"],
        }
        metrics.update({f"{run['track']}.{name}": score for name, score in scores.items() if score is not None})
    # The scorer reports observed failures and missing pages without treating them as replay failures.
    return EvalResult(CaseStatus.PASSED, deterministic_metrics=metrics, trace=report)
