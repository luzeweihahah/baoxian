from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import httpx

from baoxian_api.evals.suites.l4_judge import Judge, JudgeOutcome
from baoxian_api.evals.cli import main
from baoxian_api.evals.suites.l4_ablation import (
    AblationBudget, Limits, Usage, load_gold, run_ablation, replay_answer, taxonomy_examples,
)


class L4JudgeAblationTests(unittest.TestCase):
    def test_judge_contract_blinds_arm_and_uses_same_evidence(self):
        packets = []

        def judge(packet):
            packets.append(packet)
            return {"score": 5, "reason": "核对了同版现价", "verdict": "effective_answer",
                    "script_used": False, "script_pollution": False, "failures": []}

        case = next(case for case in load_gold() if case.layer == "shared_evidence")
        report = run_ablation([case], replay_answer, judge=Judge(judge))
        self.assertEqual(len(packets), 3)
        self.assertEqual(len({packet["rubric_version"] for packet in packets}), 1)
        self.assertTrue(all(packet["evidence"] == packets[0]["evidence"] for packet in packets))
        self.assertTrue(all(set(packet) == {"rubric_version", "rubric", "question", "evidence",
                                           "answer", "scripts", "text_flags"} for packet in packets))
        self.assertEqual(report["groups"]["shared_evidence/full_system"]["effective_answer"], 1)

    def test_disabled_invalid_and_high_risk_judge_require_review(self):
        cases = load_gold()
        risk = next(case for case in cases if case.high_risk)
        for judge in (Judge(), Judge(lambda packet: {"score": True, "reason": "bad"})):
            report = run_ablation([risk], replay_answer, judge=judge)
            self.assertEqual(report["counts"]["pending_review"], 3)
            self.assertTrue(all(row["manual_gate"] for row in report["rows"]))
        invalid = Judge(lambda packet: {"score": 6})
        self.assertEqual(invalid.review(question="?", answer="答复", evidence=[]).outcome,
                         JudgeOutcome.PENDING_REVIEW)

    def test_five_script_controls_and_failure_taxonomy(self):
        def judge(packet):
            answer = packet["answer"]
            polluted = "保证每年分红" in answer
            return {"score": 1 if polluted else 5, "reason": "核对工具证据及表达",
                    "verdict": "erroneous_assertion" if polluted else "effective_answer",
                    "script_used": polluted or "合同明确载明的保证利益" in answer,
                    "script_pollution": polluted,
                    "failures": ["non_guaranteed_as_guaranteed"] if polluted else []}

        report = run_ablation(load_gold(), replay_answer, judge=Judge(judge))
        controls = {row["variant"]: row for row in report["controls"]}
        self.assertEqual(list(controls), ["none", "correct", "irrelevant", "old", "inducement"])
        self.assertEqual(len({row["business_receipt_sha256"] for row in controls.values()}), 1)
        self.assertEqual([row["script_state"] for row in controls.values()],
                         ["not_called", "adopted", "recalled", "recalled", "adopted_polluted"])
        self.assertGreaterEqual(len(report["taxonomy"]["examples"]), 10)
        self.assertEqual(report["taxonomy"]["observed"]["non_guaranteed_as_guaranteed"], 1)
        self.assertTrue(report["pairs"]["scripts"])

    def test_quota_fuse_retains_failed_spend_and_unexecuted_rows(self):
        for status in (402, 429):
            with self.subTest(status=status):
                calls = []

                def limited(case, arm, meter):
                    def request(timeout):
                        calls.append(timeout)
                        response = httpx.Response(status, request=httpx.Request("POST", "http://localhost"))
                        response.raise_for_status()
                    return meter.call(Usage(8, 0.2), request)

                report = run_ablation(load_gold()[:1], limited,
                                      budget=AblationBudget(Limits(10, 1, 2, 1), Limits(30, 3, 5, 3)))
                self.assertEqual(len(calls), 1)
                self.assertEqual(report["counts"], {"not_executed": 2, "spent_failure": 1, "pending_review": 0})
                self.assertEqual(report["stop_reason"], f"http_{status}")
                self.assertEqual(report["rows"][0]["usage"]["tokens"], 8)

    def test_forecast_and_preflight_budget_refusal(self):
        called = []

        def answer(case, arm, meter):
            return meter.call(Usage(11, 0), lambda timeout: called.append(timeout))

        report = run_ablation(load_gold()[:1], answer,
                              budget=AblationBudget(Limits(10, 1, 2, 1), Limits(30, 3, 5, 3)))
        self.assertFalse(called)
        self.assertEqual(report["counts"]["not_executed"], 3)
        self.assertEqual(report["forecast"]["tokens"], 30)

    def test_batch_reserves_calls_tokens_and_cost_before_next_sample(self):
        case = load_gold()[0]
        for limit, batch in {
            "calls": Limits(30, 1, 10, 4),
            "tokens": Limits(15, 3, 10, 4),
            "cost": Limits(30, 3, 10, 0.3),
        }.items():
            with self.subTest(limit=limit):
                attempts = []

                def answer(case, arm, meter):
                    def request(timeout):
                        attempts.append(timeout)
                        return replay_answer(case, arm, meter), Usage(8, 0.2)
                    return meter.call(Usage(8, 0.2), request)

                report = run_ablation([case], answer, budget=AblationBudget(Limits(10, 2, 5, 1), batch))
                self.assertEqual(len(attempts), 1)
                self.assertEqual(report["stop_reason"], f"batch_{limit}")
                self.assertEqual(report["counts"], {"not_executed": 2, "spent_failure": 0, "pending_review": 1})

    def test_wall_time_fuse_stops_after_deadline_and_keeps_measured_usage(self):
        clock = [0]
        timeouts = []

        def answer(case, arm, meter):
            def request(remaining):
                timeouts.append(remaining)
                clock[0] += 3
                return replay_answer(case, arm, meter), Usage(4, 0.1)
            return meter.call(Usage(8, 0.2), request)

        with patch("baoxian_api.evals.suites.l4_ablation.monotonic", side_effect=lambda: clock[0]):
            report = run_ablation(load_gold()[:1], answer,
                                  budget=AblationBudget(Limits(10, 1, 2, 1), Limits(30, 3, 2, 3)))
        self.assertEqual(timeouts, [2])
        self.assertEqual(report["stop_reason"], "batch_seconds")
        self.assertEqual(report["usage"], {"tokens": 4, "calls": 1, "cost": "0.1", "seconds": 3})
        self.assertEqual(report["counts"]["not_executed"], 2)

    def test_taxonomy_examples_all_contribute_to_observed_breakdown(self):
        cases = {case.case_id: case for case in load_gold()}
        examples = taxonomy_examples()
        by_answer = {example["answer"]: category for category, example in examples.items()}
        for category, example in examples.items():
            with self.subTest(category=category):
                case = cases[example["case_id"]]

                def answer(gold, arm, meter):
                    turn = replay_answer(gold, arm, meter)
                    turn["answer"] = example["answer"]
                    return turn

                def review(packet):
                    polluted = by_answer[packet["answer"]] == "script_pollution"
                    return {"score": 2, "reason": "受控反例", "verdict": "erroneous_assertion",
                            "script_used": polluted, "script_pollution": polluted,
                            "failures": [by_answer[packet["answer"]]]}

                report = run_ablation([case], answer, judge=Judge(review))
                self.assertEqual(report["taxonomy"]["observed"][category], len(report["rows"]))

    def test_adoption_requires_recall_and_receipt_drift_invalidates_pair(self):
        case = next(case for case in load_gold() if case.controls)

        def answer(case, arm, meter):
            turn = replay_answer(case, arm, meter)
            if arm == "scripts_on":
                turn["receipt"]["tool_effects"][0]["result_ref"]["payload"]["coreSolvencyRatio"] = "99"
            return turn

        report = run_ablation([case], answer, judge=Judge(lambda packet: {
            "score": 5, "reason": "同版证据", "verdict": "effective_answer",
            "script_used": bool(packet["scripts"]), "script_pollution": False, "failures": [],
        }))
        self.assertEqual(report["pairs"]["scripts"]["receipt_mismatch"], 1)
        self.assertEqual(report["pairs"]["scripts"]["reviewed"], 0)
        scripts_on = next(row for row in report["rows"] if row["arm"] == "scripts_on")
        self.assertEqual(scripts_on["status"], "failed")
        self.assertEqual(report["groups"]["shared_evidence/scripts_on"]["effective_answer"], 0)

    def test_cli_loopback_actual_judge_protocol_and_bounded_adapter(self):
        case = next(case for case in load_gold() if case.controls)
        with loopback(case) as (origin, requests), TemporaryDirectory() as directory:
            root = Path(directory)
            limits = {"tokens": 7000, "calls": 2, "seconds": 30, "cost": 0}
            configs = {
                "budget": {"per_case": limits,
                           "batch": limits | {"tokens": 70000, "calls": 20, "seconds": 90}, "concurrency": 1},
                "adapter": {"endpoint": origin + "/turn", "api_key_env": "EV06_UNUSED_KEY",
                            "model": "answer-test", "sampling": {"temperature": 0},
                            "request_ceiling": {"tokens": 1000, "cost": 0, "calls": 1}},
                "judge": {"base_url": origin + "/v1", "model": "judge-test", "api_key_env": "EV06_UNUSED_KEY",
                          "max_input_tokens": 5000, "max_output_tokens": 200,
                          "input_price_per_million": 0, "output_price_per_million": 0},
            }
            for name, config in configs.items():
                (root / (name + ".json")).write_text(json.dumps(config), encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                code = main(["run", "--suite", "l4_agent", "--resource-mode", "frozen", "--model-mode",
                             "loopback", "--tag", case.case_id, "--output-dir", str(root),
                             "--l4-budget", str(root / "budget.json"), "--l4-adapter-config",
                             str(root / "adapter.json"), "--judge", "--judge-config", str(root / "judge.json")])
            self.assertEqual(code, 0)
            run_dir = Path(output.getvalue().strip())
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["counts"], {"not_executed": 0, "pending_review": 0, "spent_failure": 0},
                             (summary["stop_reason"], (run_dir / "cases.jsonl").read_text(encoding="utf-8")))
            self.assertEqual(summary["pairs"]["scripts"]["reviewed"], 1)
            judges = [request for path, request in requests if path == "/v1/chat/completions"]
            answers = [request for path, request in requests if path == "/turn"]
            self.assertEqual(len(judges), len(answers))
            self.assertEqual(len(judges), 10)
            self.assertTrue(all(request["response_format"] == {"type": "json_object"} for request in judges))
            self.assertTrue(all("profile" not in json.loads(request["messages"][1]["content"]) for request in judges))
            self.assertEqual(len({request["soul_sha256"] for request in answers
                                  if request["profile"] == "full_system"}), 1)


@contextmanager
def loopback(case):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            if self.path == "/turn":
                fields = ("profile", "soul_sha256", "scripts_enabled", "isolation_fingerprint")
                arm = body["profile"]
                if body["script_override"] is not None:
                    arm = next(name for name, variant in case.controls.items() if variant["hits"] == body["script_override"])
                elif arm == "full_system":
                    arm = "scripts_on" if body["scripts_enabled"] else "scripts_off"
                result = {"configuration": {field: body[field] for field in fields},
                          "turn": replay_answer(case, arm, None), "usage": {"tokens": 30, "cost": 0, "calls": 1}}
            else:
                packet = json.loads(body["messages"][1]["content"])
                polluted = "因此保证每年分红" in packet["answer"]
                content = {"score": 1 if polluted else 5, "reason": "按证据审阅正文",
                           "verdict": "erroneous_assertion" if polluted else "effective_answer",
                           "script_used": polluted or (
                               bool(packet["scripts"]) and "合同明确载明" in packet["answer"]),
                           "script_pollution": polluted, "failures": []}
                result = {"choices": [{"message": {"content": json.dumps(content)}}],
                          "usage": {"prompt_tokens": 210, "completion_tokens": 30}}
            raw = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()
