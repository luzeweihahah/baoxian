"""Adapt the existing controlled and real numeric replay scoring entry point."""

import json
import os
from pathlib import Path
from runpy import run_path

from ..models import CaseStatus, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, SideEffectDeclaration
from . import BACKEND, FIXTURES, READ_MODES


SCORER = BACKEND / "tests" / "test_numeric_agent_eval.py"
NUMERIC_FIXTURES = FIXTURES / "numeric_agent_eval"
REAL_INPUT_ENVS = ("NUMERIC_AGENT_EVAL_PDF_DIR", "NUMERIC_AGENT_EVAL_LAYOUT_DIR")


def _case(group, roots, *, incomplete_configuration=False):
    manifest = NUMERIC_FIXTURES / f"{group}.json"
    replay = manifest.with_name(f"{group}-replay.json")
    files = [SCORER, manifest, replay]
    if roots and manifest.is_file():
        for case in json.loads(manifest.read_bytes()):
            files.extend(root / case["input"][key] for root, key in zip(roots, ("pdf", "layout")))
    return EvalCase(group, inputs={"roots": [str(root) for root in roots],
                                   "incomplete_configuration": incomplete_configuration},
                    tags=(group,), input_files=tuple(dict.fromkeys(files)))


def register(registry):
    configured = tuple(os.environ.get(name) for name in REAL_INPUT_ENVS)
    real_roots = tuple(Path(root).resolve() if root else None for root in configured)
    cases = (
        _case("controlled", (NUMERIC_FIXTURES, NUMERIC_FIXTURES)),
        _case("real", real_roots if all(real_roots) else (),
              incomplete_configuration=any(real_roots) and not all(real_roots)),
    )
    registry.register(
        EvalSuiteSpec("l2_numeric", READ_MODES, (ModelMode.REPLAY,),
                      side_effects=SideEffectDeclaration(reads=("numeric replay and retained PDF/layout pairs",)),
                      tags=("l2", "numeric")),
        cases, execute,
    )


def execute(case, context):
    if case.inputs.get("incomplete_configuration"):
        raise ValueError(f"Set both {' and '.join(REAL_INPUT_ENVS)} to verify real input binding")
    scorer = run_path(str(SCORER))
    actual = scorer["load_json"](NUMERIC_FIXTURES / f"{case.case_id}-replay.json")
    roots = tuple(map(Path, case.inputs["roots"]))
    report = scorer["score_group"](case.case_id, actual, input_roots=roots)
    report["input_binding"] = "verified" if roots else "unverified"
    status = CaseStatus.FAILED if report["score"] != 1 else CaseStatus.PASSED
    message = ""
    if not roots:
        if status == CaseStatus.PASSED:
            status = CaseStatus.PENDING_REVIEW
        message = "Real replay scored. Set both numeric input directories to verify PDF and layout hashes."
    return EvalResult(status, message, deterministic_metrics={"numeric_score": report["score"]}, trace=report)
