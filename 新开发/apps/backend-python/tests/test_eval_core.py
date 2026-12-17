import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from baoxian_api.evals.models import (
    CaseStatus, EvalBudget, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, ResourceMode,
    SideEffectDeclaration,
)
from baoxian_api.evals.runner import EvalRunner, SuiteRegistry


BACKEND = Path(__file__).resolve().parents[1]


def cli(*args):
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "baoxian_api.evals", *map(str, args)],
        cwd=BACKEND, capture_output=True, text=True, encoding="utf-8",
    )


class CliTests(unittest.TestCase):
    def test_list_exposes_the_synthetic_suite_and_its_two_modes(self):
        result = cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        suite = next(suite for suite in json.loads(result.stdout) if suite["suite_id"] == "synthetic_smoke")
        self.assertEqual(suite["suite_id"], "synthetic_smoke")
        self.assertEqual(suite["allowed_resource_modes"], ["frozen"])
        self.assertEqual(suite["allowed_model_modes"], ["replay"])

    def test_run_and_report_write_complete_local_artifacts(self):
        with tempfile.TemporaryDirectory() as output:
            result = cli(
                "run", "--suite", "synthetic_smoke", "--tag", "smoke",
                "--resource-mode", "frozen", "--model-mode", "replay",
                "--output-dir", output,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            run_dir, = Path(output).iterdir()
            self.assertEqual({p.name for p in run_dir.iterdir()}, {
                ".run.lock", "meta.json", "summary.json", "cases.jsonl", "traces", "report.md",
            })
            meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertRegex(meta["input_fingerprint"], r"^[0-9a-f]{64}$")
            self.assertRegex(meta["git_sha"], r"^[0-9a-f]{40}$")
            self.assertEqual(meta["suite_ids"], ["synthetic_smoke"])
            rows = [json.loads(line) for line in (run_dir / "cases.jsonl").read_text(
                encoding="utf-8",
            ).splitlines()]
            self.assertEqual([row["status"] for row in rows], ["passed"])
            self.assertEqual(list((run_dir / "traces").iterdir()), [])
            report = cli("report", run_dir)
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertEqual(report.stdout, (run_dir / "report.md").read_text(encoding="utf-8"))
            for label in ("synthetic_smoke", "smoke", "passed", "pending_review", "Failures"):
                self.assertIn(label, report.stdout)

            (run_dir / "meta.json").write_text(
                json.dumps(meta | {"input_fingerprint": "0" * 64}), encoding="utf-8",
            )
            rejected = cli("run", "--suite", "synthetic_smoke", "--resume", run_dir)
            self.assertEqual(rejected.returncode, 2, rejected.stderr)
            self.assertIn("input fingerprint", rejected.stderr)


class IsolationTests(unittest.TestCase):
    def test_write_preflight_rejects_missing_or_business_targets_before_adapter(self):
        from baoxian_api.evals.isolation import EvalIsolationConfig, IsolationError

        called = []
        registry = SuiteRegistry()
        registry.register(
            EvalSuiteSpec("write", (ResourceMode.ISOLATED_WRITE,), (ModelMode.LOOPBACK,),
                          side_effects=SideEffectDeclaration(writes=("mysql",))),
            (EvalCase("one"),),
            lambda case, context: called.append(context.isolation) or EvalResult(CaseStatus.PASSED),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = EvalRunner(registry, root / "runs")
            config = dict(database="evaluation_db", bucket_prefix="evaluation-bucket",
                          queue="evaluation-queue", state_dir=root / "state", profile="evaluation")
            config["state_dir"].mkdir()
            for changes, message in [
                (None, "isolation config"),
                ({"database": "baoxian_product"}, "database"),
                ({"bucket_prefix": "baoxian-documents-dev-v2"}, "bucket_prefix"),
                ({"queue": "crawl"}, "queue"),
                ({"queue": "crawl-dev-v2"}, "queue"),
                ({"state_dir": Path.home() / ".hermes" / "child"}, "state_dir"),
                ({"profile": "default"}, "profile"),
            ]:
                with self.subTest(changes=changes):
                    isolation = EvalIsolationConfig(**(config | changes)) if changes is not None else None
                    with self.assertRaisesRegex(IsolationError, message):
                        runner.run(resource_mode="isolated_write", model_mode="loopback", isolation=isolation)
                    self.assertEqual(called, [])
                    self.assertFalse((root / "runs").exists())
            isolation = EvalIsolationConfig(**config)
            with self.assertRaisesRegex(IsolationError, "model mode"):
                runner.run(resource_mode="isolated_write", model_mode="replay", isolation=isolation)
            with self.assertRaisesRegex(IsolationError, "resource mode"):
                runner.run(resource_mode="frozen", model_mode="loopback", isolation=isolation)
            self.assertEqual(called, [])
            runner.run(resource_mode="isolated_write", model_mode="loopback", isolation=isolation)
            self.assertEqual(called, [isolation])

    def test_readonly_mode_cannot_run_a_suite_declaring_writes(self):
        from baoxian_api.evals.isolation import IsolationError

        calls = []
        registry = SuiteRegistry()
        registry.register(
            EvalSuiteSpec("write", (ResourceMode.READONLY_SNAPSHOT,), (ModelMode.REPLAY,),
                          side_effects=SideEffectDeclaration(writes=("sqlite",))),
            (EvalCase("one"),),
            lambda case, context: calls.append(case.case_id) or EvalResult(CaseStatus.PASSED),
        )
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(registry, Path(directory))
            with self.assertRaisesRegex(IsolationError, "declares writes"):
                runner.run(resource_mode="readonly_snapshot")
            self.assertEqual(calls, [])
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_resume_rejects_missing_changed_target_suite_and_input_before_callback(self):
        from dataclasses import replace
        from baoxian_api.evals.isolation import EvalIsolationConfig, IsolationError

        calls = []
        interrupt = True

        def execute(case, context):
            calls.append((case.case_id, context.idempotency_key))
            if case.case_id == "two" and interrupt:
                raise KeyboardInterrupt
            return EvalResult(CaseStatus.PASSED)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state").mkdir()
            (root / "other-state").mkdir()
            fixture = root / "fixture.txt"
            fixture.write_text("original", encoding="utf-8")
            registry = SuiteRegistry()
            for name, cases in (
                ("suite", (EvalCase("one"), EvalCase("two", input_files=(fixture,)))),
                ("other", (EvalCase("another"),)),
            ):
                registry.register(
                    EvalSuiteSpec(name, (ResourceMode.ISOLATED_WRITE,), (ModelMode.LOOPBACK,)),
                    cases, execute,
                )
            runner = EvalRunner(registry, root / "runs")
            config = EvalIsolationConfig("eval_db", "eval-bucket", "eval-queue", root / "state", "eval")
            options = dict(suite_ids=["suite"], resource_mode="isolated_write", model_mode="loopback")
            with self.assertRaises(KeyboardInterrupt):
                runner.run(**options, isolation=config)
            run_dir, = (root / "runs").iterdir()
            interrupted_calls = calls.copy()
            with self.assertRaisesRegex(IsolationError, "isolation config"):
                runner.run(**options, resume=run_dir)
            with self.assertRaisesRegex(IsolationError, "isolation target"):
                runner.run(**options, resume=run_dir,
                           isolation=replace(config, state_dir=root / "other-state"))
            with self.assertRaisesRegex(IsolationError, "suite"):
                runner.run(**(options | {"suite_ids": ["other"]}), resume=run_dir, isolation=config)
            fixture.write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(IsolationError, "input fingerprint"):
                runner.run(**options, isolation=config, resume=run_dir)
            fixture.write_text("original", encoding="utf-8")
            meta_path = run_dir / "meta.json"
            original_meta = meta_path.read_text(encoding="utf-8")
            meta_path.write_text(json.dumps(json.loads(original_meta) | {"input_fingerprint": "0" * 64}),
                                 encoding="utf-8")
            with self.assertRaisesRegex(IsolationError, "input fingerprint"):
                runner.run(**options, isolation=config, resume=run_dir)
            meta_path.write_text(original_meta, encoding="utf-8")
            config.state_dir.rmdir()
            with self.assertRaisesRegex(IsolationError, "state_dir"):
                runner.run(**options, isolation=config, resume=run_dir)
            config.state_dir.mkdir()
            self.assertEqual(calls, interrupted_calls)
            journal = run_dir / "cases.jsonl"
            with journal.open("ab") as stream:
                stream.write(b'{"interrupted":')
            interrupt = False
            self.assertEqual(runner.run(**options, isolation=config, resume=run_dir), run_dir)
            self.assertEqual(calls, interrupted_calls + [interrupted_calls[-1]])
            self.assertEqual([json.loads(line)["case_id"] for line in journal.read_text(
                encoding="utf-8",
            ).splitlines()], ["one", "two"])


class BudgetTests(unittest.TestCase):
    def test_resume_rejects_changed_code_identity_before_updating_archive(self):
        from baoxian_api.evals.isolation import IsolationError
        from baoxian_api.evals.runner import validate_resume

        calls = []

        def execute(case, context):
            calls.append(case.case_id)
            return EvalResult(CaseStatus.PASSED)

        registry = SuiteRegistry()
        registry.register(
            EvalSuiteSpec("resume", (ResourceMode.FROZEN,), (ModelMode.REPLAY,)),
            (EvalCase("one"), EvalCase("two")), execute,
        )
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(registry, Path(directory))
            with patch("baoxian_api.evals.runner._git_identity", return_value=("original", "clean")):
                run = runner.run(budget=EvalBudget(max_cases=1))
            original_meta = (run / "meta.json").read_bytes()
            original_journal = (run / "cases.jsonl").read_bytes()
            meta = json.loads(original_meta)
            for field, identity in (
                ("git_sha", ("another-commit", "clean")),
                ("dirty_fingerprint", ("original", "different-diff")),
            ):
                with self.subTest(field=field):
                    with patch("baoxian_api.evals.runner._git_identity", return_value=identity):
                        with self.assertRaisesRegex(IsolationError, field):
                            validate_resume(
                                meta, suite_ids=("resume",), resource_mode=ResourceMode.FROZEN,
                                model_mode=ModelMode.REPLAY, input_fingerprint=meta["input_fingerprint"],
                                isolation=None,
                            )
                        with self.assertRaisesRegex(IsolationError, field):
                            runner.run(resume=run, budget=EvalBudget(max_cases=2))
                    self.assertEqual(calls, ["one"])
                    self.assertEqual((run / "meta.json").read_bytes(), original_meta)
                    self.assertEqual((run / "cases.jsonl").read_bytes(), original_journal)
            with patch("baoxian_api.evals.runner._git_identity", return_value=("original", "clean")):
                runner.run(resume=run, budget=EvalBudget(max_cases=2))
            self.assertEqual(calls, ["one", "two"])

    def test_budget_counts_trigger_and_remaining_without_extra_adapter_calls(self):
        from unittest.mock import patch
        from baoxian_api.evals.report import read_cases

        def execute(case, context):
            calls.append(case.case_id)
            return EvalResult(CaseStatus.PASSED, tokens=3, cost=0.15)

        registry = SuiteRegistry()
        registry.register(
            EvalSuiteSpec("usage", (ResourceMode.FROZEN,), (ModelMode.REPLAY,)),
            (EvalCase("one"), EvalCase("two"), EvalCase("three")), execute,
        )
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(registry, Path(directory))
            for limit, passed_or_triggered in (
                (EvalBudget(max_cases=1), "passed"),
                (EvalBudget(max_tokens=2), "budget_exceeded"),
                (EvalBudget(max_cost=0.1), "budget_exceeded"),
                (EvalBudget(max_duration_seconds=1), "budget_exceeded"),
            ):
                with self.subTest(limit=limit):
                    calls = []
                    with patch("baoxian_api.evals.runner.monotonic", side_effect=(0, 2)):
                        run = runner.run(budget=limit)
                    rows = read_cases(run)
                    self.assertEqual(calls, ["one"])
                    self.assertEqual([row["status"] for row in rows],
                                     [passed_or_triggered, "not_executed", "not_executed"])
                    self.assertEqual(sum(row["tokens"] for row in rows), 3)
                    self.assertEqual(sum(row["cost"] for row in rows), 0.15)
            calls = []
            run = runner.run(budget=EvalBudget(max_cases=1))
            runner.run(resume=run)
            self.assertEqual(calls, ["one"])
            runner.run(resume=run, budget=EvalBudget(max_cases=3))
            self.assertEqual(calls, ["one", "two", "three"])
            self.assertEqual([row["status"] for row in read_cases(run)], ["passed"] * 3)

    def test_cli_zero_case_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            result = cli("run", "--suite", "synthetic_smoke", "--output-dir", directory, "--max-cases", 0)
            self.assertEqual(result.returncode, 0, result.stderr)
            run = Path(result.stdout.strip())
            self.assertEqual(json.loads((run / "summary.json").read_text(
                encoding="utf-8",
            ))["statuses"]["not_executed"], 1)


class RedactionTests(unittest.TestCase):
    def test_archives_redact_sensitive_fields_and_unstructured_diagnostics(self):
        from baoxian_api.evals.report import read_cases

        message = (
            "Authorization: Bearer authsecret\nCookie=session=cookiesecret; next=extra-secret\n"
            "private_context: unstructured private prompt\n"
            'token="embedded-token" key_path=/home/alice/private/file.pem '
            r"path=C:\Users\alice\private\file.pem"
            "\ncontact=private@example.test"
        )
        trace = {
            "accessToken": "structured-token", "X-API-Key": "structured-key",
            "private_context": {"entire": "private conversation"}, "detail": message, "sha": "abc123",
            "request": {"api_secret_key": "structured-secret", "person_id": "identifying-123"},
        }

        def execute(case, context):
            if case.case_id == "crashed":
                raise RuntimeError(message)
            status = CaseStatus.PASSED if case.case_id == "good" else CaseStatus.FAILED
            return EvalResult(status, message=message, trace=trace)

        registry = SuiteRegistry()
        registry.register(
            EvalSuiteSpec("sensitive", (ResourceMode.FROZEN,), (ModelMode.REPLAY,)),
            (EvalCase("good"), EvalCase("bad"), EvalCase("crashed")), execute,
        )
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(registry, Path(directory))
            for options, expected_traces in (({}, 2), ({"trace": True}, 3), ({"trace_sample": 1}, 3)):
                run = runner.run(**options)
                self.assertEqual(len(list((run / "traces").glob("*.json"))), expected_traces)
                rows = read_cases(run)
                self.assertEqual([row["status"] for row in rows], ["passed", "failed", "infra_error"])
                payload = json.loads((run / rows[1]["trace_ref"]).read_text(encoding="utf-8"))
                self.assertEqual(payload["trace"]["sha"], "abc123")
                self.assertEqual(payload["trace"]["accessToken"], "[REDACTED]")
                contents = "\n".join(path.read_text(encoding="utf-8") for path in run.rglob("*")
                                     if path.suffix in {".json", ".jsonl", ".md"})
                for secret in ("authsecret", "cookiesecret", "extra-secret", "embedded-token", "alice",
                               "structured-token", "structured-key", "structured-secret", "private conversation",
                               "private@example.test", "identifying-123", "unstructured private prompt"):
                    self.assertNotIn(secret, contents)


class ComparisonTests(unittest.TestCase):
    def test_cli_compare_rejects_loss_of_passed_deterministic_coverage(self):
        from baoxian_api.evals.compare import compare_runs

        registry = SuiteRegistry()
        registry.register(
            EvalSuiteSpec("coverage", (ResourceMode.FROZEN,), (ModelMode.REPLAY,)),
            (EvalCase("one"),),
            lambda case, context: EvalResult(CaseStatus.PASSED, deterministic_metrics={"accuracy": 1}),
        )
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(registry, Path(directory))
            with patch("baoxian_api.evals.runner._git_identity", return_value=("original", "clean")):
                baseline, candidate = runner.run(), runner.run(budget=EvalBudget(max_cases=0))
            journal = candidate / "cases.jsonl"
            passed_row = json.loads((baseline / "cases.jsonl").read_text(encoding="utf-8"))
            for status in (
                "not_executed", "pending_review", "infra_error", "skipped", "budget_exceeded",
                "budget_exhausted", "missing_row", "missing_journal",
            ):
                with self.subTest(status=status):
                    if status == "missing_journal":
                        journal.unlink()
                    elif status == "missing_row":
                        journal.write_text("", encoding="utf-8")
                    elif status != "not_executed":
                        journal.write_text(json.dumps(passed_row | {"status": status}) + "\n", encoding="utf-8")
                    report = compare_runs(baseline, candidate)
                    self.assertEqual(report.status, "regression")
                    self.assertEqual(report.regressions, ("coverage/one",))
                    self.assertNotIn("pass_rate", report.metrics)
                    result = cli("compare", baseline, candidate, "--fail-on-regression")
                    self.assertEqual(result.returncode, 2 if status.startswith("missing_") else 1, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["regressions"], ["coverage/one"])

    def test_cli_compare_synthetic_runs_passes_regression_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            runs = []
            for _ in range(2):
                run = cli("run", "--suite", "synthetic_smoke", "--output-dir", directory)
                self.assertEqual(run.returncode, 0, run.stderr)
                runs.append(run.stdout.strip())
            result = cli("compare", *runs, "--fail-on-regression")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "ok")
            result = cli("report", runs[1])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Failures", result.stdout)

    def test_deterministic_score_or_coverage_loss_fails_the_cli_gate(self):
        def run(statuses, scores=(1, 0), model_mode=ModelMode.REPLAY, cases=None, tokens=1,
                resource_mode=ResourceMode.FROZEN, deterministic_status=True):
            registry = SuiteRegistry()
            registry.register(
                EvalSuiteSpec("paired", (resource_mode,), (model_mode,),
                              deterministic_status=deterministic_status),
                cases or (EvalCase("one"), EvalCase("two")),
                lambda case, context: EvalResult(
                    statuses[case.case_id == "two"], tokens=tokens,
                    deterministic_metrics={"accuracy": scores[case.case_id == "two"]},
                ),
            )
            return EvalRunner(registry, Path(directory)).run(
                resource_mode=resource_mode, model_mode=model_mode,
            )

        with tempfile.TemporaryDirectory() as directory:
            baseline = run(("passed", "failed"))
            candidate = run(("failed", "passed"), scores=(0, 1), tokens=4)
            result = cli("compare", baseline, candidate, "--fail-on-regression")
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(result.stdout)
            self.assertTrue(report["comparable"])
            self.assertEqual(report["status"], "regression")
            self.assertEqual(report["regressions"], ["paired/one"])
            self.assertEqual(report["fixes"], ["paired/two"])
            self.assertEqual(report["metrics"]["accuracy"]["paired_cases"], 2)
            self.assertEqual(report["metrics"]["accuracy"]["delta"], 0)
            self.assertEqual(report["usage"]["tokens"]["delta"], 6)
            self.assertIn("duration_seconds", report["usage"])
            self.assertEqual(cli("compare", baseline, candidate).returncode, 0)

            infra = run(("infra_error", "pending_review"), tokens=50)
            result = cli("compare", baseline, infra, "--fail-on-regression")
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)["regressions"], ["paired/one"])
            self.assertEqual(json.loads(result.stdout)["excluded_from_pass_rate"], ["paired/one", "paired/two"])
            subjective_baseline = run(("passed", "passed"), deterministic_status=False)
            subjective_candidate = run(("failed", "failed"), deterministic_status=False)
            result = cli("compare", subjective_baseline, subjective_candidate, "--fail-on-regression")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["metrics"]["accuracy"]["paired_cases"], 2)

            for different in (
                run(("passed", "failed"), model_mode=ModelMode.LOOPBACK),
                run(("passed", "failed"), resource_mode=ResourceMode.READONLY_SNAPSHOT),
                run(("passed", "failed"), cases=(EvalCase("one"),)),
                run(("passed", "failed"), cases=(EvalCase("one", inputs={"changed": True}), EvalCase("two"))),
            ):
                result = cli("compare", baseline, different, "--fail-on-regression")
                self.assertEqual(result.returncode, 2, result.stderr)
                report = json.loads(result.stdout)
                self.assertFalse(report["comparable"])
                self.assertEqual(report["status"], "incomparable")
                self.assertTrue(report["reasons"])
