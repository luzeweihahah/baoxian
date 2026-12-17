"""Score audited numeric points from frozen replays or an imported extraction."""

import json
import os
from pathlib import Path
from runpy import run_path

from ..models import CaseStatus, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, SideEffectDeclaration
from . import BACKEND, FIXTURES, READ_MODES


SCORER = BACKEND / "tests" / "test_numeric_agent_eval.py"
NUMERIC_FIXTURES = FIXTURES / "numeric_agent_eval"
REAL_INPUT_ENVS = ("NUMERIC_AGENT_EVAL_PDF_DIR", "NUMERIC_AGENT_EVAL_LAYOUT_DIR")
CANDIDATE_ENV = "BAOXIAN_L2_NUMERIC_CANDIDATE_PATH"


def _case(group, roots, *, candidate=None, incomplete_configuration=False):
    manifest = NUMERIC_FIXTURES / f"{group}.json"
    replay = manifest.with_name(f"{group}-replay.json")
    files = [SCORER, manifest, candidate or replay]
    if roots and manifest.is_file():
        for case in json.loads(manifest.read_bytes()):
            files.extend(root / case["input"][key] for root, key in zip(roots, ("pdf", "layout")))
    return EvalCase(group, inputs={"roots": [str(root) for root in roots],
                                   "candidate": str(candidate) if candidate else None,
                                   "incomplete_configuration": incomplete_configuration},
                    tags=(group,), input_files=tuple(dict.fromkeys(files)))


def register(registry):
    """The optional candidate JSON maps real_bound case IDs to source hashes and audited observations."""
    configured = tuple(os.environ.get(name) for name in REAL_INPUT_ENVS)
    real_roots = tuple(Path(root).resolve() if root else None for root in configured)
    candidate_path = os.environ.get(CANDIDATE_ENV)
    candidate = Path(candidate_path).resolve() if candidate_path else None
    cases = (
        _case("controlled", (NUMERIC_FIXTURES, NUMERIC_FIXTURES)),
        _case("real_bound", (NUMERIC_FIXTURES / "real_bound", NUMERIC_FIXTURES / "real_bound"),
              candidate=candidate),
        _case("real", real_roots if all(real_roots) else (),
              incomplete_configuration=any(real_roots) and not all(real_roots)),
    )
    registry.register(
        EvalSuiteSpec("l2_numeric", READ_MODES, (ModelMode.REPLAY,),
                      side_effects=SideEffectDeclaration(reads=("numeric candidate or replay and retained PDF/layout pairs",)),
                      tags=("l2", "numeric")),
        cases, execute,
    )


def execute(case, context):
    if case.inputs.get("incomplete_configuration"):
        raise ValueError(f"Set both {' and '.join(REAL_INPUT_ENVS)} to verify real input binding")
    scorer = run_path(str(SCORER))
    candidate = case.inputs.get("candidate")
    if candidate and Path(candidate).is_relative_to(NUMERIC_FIXTURES.resolve()):
        raise ValueError(f"{CANDIDATE_ENV} must point to an extraction outside the numeric fixture directory")
    source = "external_candidate" if candidate else "frozen_replay_smoke"
    actual = scorer["load_json"](candidate or NUMERIC_FIXTURES / f"{case.case_id}-replay.json")
    roots = tuple(map(Path, case.inputs["roots"]))
    report = scorer["score_group"](case.case_id, actual, input_roots=roots)
    report["input_binding"] = "verified" if roots else "unverified"
    report["candidate_source"] = source
    status = CaseStatus.FAILED if report["score"] != 1 else CaseStatus.PASSED
    message = "Scored imported numeric extraction." if candidate else "Frozen replay scored as a scorer smoke test."
    if not roots:
        if status == CaseStatus.PASSED:
            status = CaseStatus.PENDING_REVIEW
        message = "Real replay scored. Set both numeric input directories to verify PDF and layout hashes."
    return EvalResult(status, message, deterministic_metrics={"numeric_score": report["score"]}, trace=report)
