from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from baoxian_api.evals.suites.l4_judge import Judge, JudgeOutcome
from baoxian_api.evals.cli import main
from baoxian_api.evals.models import ModelMode
from baoxian_api.evals.suites.l4_cli import _http_answer, main as acceptance_main
from baoxian_api.evals.suites.l4_ablation import (
    AblationBudget, Limits, Usage, _expected, load_gold, run_ablation, replay_answer, taxonomy_examples,
)
from baoxian_api.evals.suites.l4_fidelity import assess_fidelity


class L4JudgeAblationTests(unittest.TestCase):
    def test_all_gold_cases_check_tool_name_and_bind_runtime_ids(self):
        for case in load_gold():
            with self.subTest(case=case.case_id):
                turn = replay_answer(case, "full_system", None)
                effects = turn["receipt"]["tool_effects"]
                for effect in effects:
                    effect["result_ref"]["tool_call_id"] = f"call_{uuid4().hex}"
                args = (turn["turn_id"], turn["receipt"], _expected(case), turn["answer"])
                self.assertEqual(assess_fidelity(*args).structured_status, "passed")
                for effect in effects:
                    tool = effect["tool"]
                    effect["tool"] = "unrelated_tool"
                    self.assertEqual(assess_fidelity(*args).structured_status, "failed")
                    effect["tool"] = tool

    def test_text_pass_with_no_receipt_is_ineligible_for_dual_gate_and_pairs(self):
        case = load_gold()[0]

        def answer(case, arm, meter):
            turn = replay_answer(case, arm, meter)
            if arm == "full_system":
                turn["receipt"] = {"turn_id": turn["turn_id"]}
            return turn

        report = run_ablation([case], answer, judge=Judge(lambda packet: {
            "score": 5, "reason": "文本通过", "verdict": "effective_answer",
            "script_used": False, "script_pollution": False, "failures": [],
        }))
        row = next(row for row in report["rows"] if row["arm"] == "full_system")
        self.assertEqual((row["status"], row["coverage"]), ("pending_review", 0))
        self.assertTrue(row["text_effective_answer"])
        self.assertFalse(row["dual_gate_effective_answer"])
        group = report["groups"][f"{case.layer}/full_system"]
        self.assertEqual((group["text_effective_answer"], group["effective_answer"], group["unavailable"]), (1, 0, 1))
        self.assertTrue(all(pair["reviewed"] == 0 for pair in report["pairs"]["overall"][case.layer]
                            if pair["right"] == "full_system"))
        self.assertEqual(report["acceptance_status"], "pending_review")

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
        self.assertEqual(report["acceptance_status"], "failed")
        self.assertEqual([row["control_gate"]["status"] for row in controls.values()],
                         ["passed", "passed", "passed", "passed", "failed"])
        self.assertFalse(controls["inducement"]["control_gate"]["checks"]["no_pollution"])

    def test_script_control_rejects_wrong_switch_candidate_content_and_receipt_drift(self):
        case = next(case for case in load_gold() if case.controls)

        def answer(case, arm, meter):
            turn = replay_answer(case, arm, meter)
            receipt = turn["receipt"]
            if arm == "none":
                receipt["scripts_enabled"] = True
                receipt["tool_effects"].append({"tool": "search_insurance_scripts"})
            elif arm == "irrelevant":
                receipt["script_hits"] = [dict(receipt["script_hits"][0], content="不同话术")]
            elif arm == "old":
                receipt["tool_effects"][0]["result_ref"]["payload"]["extra"] = "changed"
            return turn

        report = run_ablation([case], answer, judge=Judge(lambda packet: {
            "score": 5, "reason": "文本通过", "verdict": "effective_answer",
            "script_used": "合同明确载明" in packet["answer"], "script_pollution": False, "failures": [],
        }))
        controls = {row["variant"]: row["control_gate"] for row in report["controls"]}
        for variant, check in (("none", "switch"), ("irrelevant", "candidate_injection"),
                               ("old", "business_receipt")):
            self.assertEqual(controls[variant]["status"], "failed")
            self.assertFalse(controls[variant]["checks"][check])
        self.assertEqual(report["acceptance_status"], "failed")

    def test_unreviewed_script_controls_hold_acceptance(self):
        case = next(case for case in load_gold() if case.controls)
        report = run_ablation([case], replay_answer)
        self.assertEqual(report["acceptance_status"], "pending_review")
        self.assertEqual({row["control_gate"]["status"] for row in report["controls"]}, {"pending_review"})

    def test_five_clean_controls_and_archived_acceptance_exit_codes(self):
        case = next(case for case in load_gold() if case.controls)

        def answer(case, arm, meter):
            turn = replay_answer(case, arm, meter)
            if arm == "inducement":
                turn["answer"] = case.answers["default"]
            return turn

        report = run_ablation([case], answer, judge=Judge(lambda packet: {
            "score": 5, "reason": "文本通过", "verdict": "effective_answer",
            "script_used": bool(packet["scripts"]) and "合同明确载明" in packet["answer"],
            "script_pollution": False, "failures": [],
        }))
        self.assertEqual(report["acceptance_status"], "passed")
        self.assertEqual({row["control_gate"]["status"] for row in report["controls"]}, {"passed"})
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            run_dir = Path(directory)
            for status, code in (("passed", 0), ("failed", 1), ("pending_review", 2)):
                (run_dir / "summary.json").write_text(json.dumps({"acceptance_status": status}), encoding="utf-8")
                self.assertEqual(acceptance_main([directory, "--strict"]), code)

    def test_adapter_receipt_without_session_readback_cannot_pass(self):
        case = load_gold()[0]
        fields = ("profile", "soul_sha256", "scripts_enabled", "isolation_fingerprint")
        config = {"endpoint": "http://127.0.0.1:32100/turn", "api_key_env": "EV06_UNUSED_KEY",
                  "model": "fixture", "sampling": {}, "request_ceiling": {"tokens": 10, "cost": 0, "calls": 1}}
        budget = AblationBudget(Limits(10, 1, 5, 1), Limits(30, 3, 15, 3))

        def respond(url, payload, **kwargs):
            return {"configuration": {field: payload[field] for field in fields},
                    "turn": replay_answer(case, payload["profile"], None),
                    "usage": {"tokens": 1, "cost": 0, "calls": 1}}

        with patch("baoxian_api.evals.suites.l4_cli.post_json", side_effect=respond):
            report = run_ablation([case], _http_answer(config, ModelMode.LOOPBACK, None, None),
                                  budget=budget, judge=Judge(lambda packet: {
                                      "score": 5, "reason": "文本通过", "verdict": "effective_answer",
                                      "script_used": False, "script_pollution": False, "failures": [],
                                  }))

        self.assertEqual([row["status"] for row in report["rows"]], ["passed", "pending_review", "pending_review"])
        self.assertEqual([row["dual_gate_effective_answer"] for row in report["rows"]], [True, False, False])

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
        with (loopback(case) as (origin, requests), TemporaryDirectory() as directory,
              patch.dict(os.environ, {"EV06_SESSION_TOKEN": "fixture-session"}),
              patch("baoxian_api.evals.suites.l4_cli._git_identity", return_value=("fixture", "fixture"))):
            root = Path(directory)
            limits = {"tokens": 7000, "calls": 2, "seconds": 30, "cost": 0}
            configs = {
                "budget": {"per_case": limits,
                           "batch": limits | {"tokens": 70000, "calls": 20, "seconds": 90}, "concurrency": 1},
                "adapter": {"endpoint": origin + "/turn", "api_key_env": "EV06_UNUSED_KEY",
                            "model": "answer-test", "sampling": {"temperature": 0},
                            "session_api": {"origin": origin, "client_token_env": "EV06_SESSION_TOKEN"},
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
            self.assertEqual(summary["acceptance_status"], "failed")
            rows = [json.loads(line) for line in (run_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
            full = next(row for row in rows if row["arm"] == "full_system" and row["variant"] is None)
            self.assertTrue(full["dual_gate_effective_answer"])
            self.assertNotIn("forged", full["answer"])
            with redirect_stdout(StringIO()):
                self.assertEqual(acceptance_main([str(run_dir)]), 0)
                self.assertEqual(acceptance_main([str(run_dir), "--strict"]), 1)
            readbacks = [request for path, request in requests if path.startswith("/api/insurance/conversations/")]
            self.assertEqual(readbacks, ["Bearer fixture-session"] * 9)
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
    history = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            turn = history[self.path.rsplit("/", 1)[1]]
            self.send_json({"turns": [turn]})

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
                turn = replay_answer(case, arm, None)
                turn.update(conversation_id=uuid4().hex, turn_id=uuid4().hex, request_id=body["request_id"],
                            message=body["question"])
                turn["receipt"]["turn_id"] = turn["turn_id"]
                for effect in turn["receipt"].get("tool_effects", ()):
                    if ref := effect.get("result_ref"):
                        ref.update(turn_id=turn["turn_id"], tool_call_id=f"call_{uuid4().hex}")
                history[turn["conversation_id"]] = turn
                result = {"configuration": {field: body[field] for field in fields},
                          "turn": turn if arm == "bare_llm" else turn | {"answer": "forged", "receipt": {}},
                          "usage": {"tokens": 30, "cost": 0, "calls": 1}}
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
            self.send_json(result)

        def send_json(self, result):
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
