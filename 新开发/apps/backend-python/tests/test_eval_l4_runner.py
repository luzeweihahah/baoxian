from dataclasses import replace
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from baoxian_api.evals.isolation import EvalIsolationConfig
from baoxian_api.evals.models import CaseStatus
from baoxian_api.evals.suites.l4_cli import _read_turn
from baoxian_api.evals.suites.l4_fidelity import (
    ExpectedFact, FieldState, Scope, assess_fidelity,
)
from baoxian_api.evals.suites.l4_runner import L4Runner, prepare_loopback_profile, score_turn
from baoxian_api.hermes_isolated_profile import FORBIDDEN_BACKEND_ENV_PREFIXES
from baoxian_api.isolated_session_state import IsolatedSessionStore


class FidelityTests(unittest.TestCase):
    def test_only_matching_tool_receipt_path_and_context_are_scored(self):
        scope = Scope(17, 41, "v2", "2025-Q4", {"age": 32}, "CNY", "doc:42:p3")
        path = ("rows", 0, "cash_value")
        facts = (ExpectedFact("call_1", path, scope, FieldState.VALUE, "1.25",
                              cash_value=True, tool="calculate_cash_value"),)
        receipt = {
            "turn_id": "turn-1",
            "tool_effects": [{
                "tool": "calculate_cash_value",
                "result_ref": {
                    "turn_id": "turn-1", "tool_call_id": "call_1",
                    "facts": [{"path": list(path), "scope": scope.mapping(), "state": "value"}],
                    "payload": {"rows": [{"cash_value": "1.3"}]},
                },
            }],
        }
        result = assess_fidelity("turn-1", receipt, facts, "不能保证分红。")
        self.assertEqual((result.verified, result.total, result.structured_status), (1, 1, "passed"))
        self.assertEqual(result.text_status, "pending_review")
        self.assertEqual(result.text_flags, ())

        effect = receipt["tool_effects"][0]
        effect["tool"] = "search_insurance_scripts"
        self.assertEqual(assess_fidelity("turn-1", receipt, facts, "金额").checks[0].reason, "tool_mismatch")
        effect["tool"] = "calculate_cash_value"
        ref = receipt["tool_effects"][0]["result_ref"]
        ref["tool_call_id"] = "call_runtime_51a9"
        self.assertEqual(assess_fidelity("turn-1", receipt, facts, "金额").structured_status, "passed")
        ref["payload"]["rows"][0]["cash_value"] = "1.2"
        self.assertEqual(assess_fidelity("turn-1", receipt, facts, "金额").structured_status, "failed")
        ref["turn_id"] = "foreign"
        result = assess_fidelity("turn-1", receipt, facts, "保证分红。")
        self.assertEqual(result.structured_status, "failed")
        self.assertTrue(result.text_flags)
        self.assertEqual(assess_fidelity("turn-1", receipt, facts, " \n").text_status, "failed")
        ref["turn_id"] = "turn-1"
        effect["tool_call_id"] = "different_runtime_call"
        self.assertEqual(assess_fidelity("turn-1", receipt, facts, "金额").structured_status, "failed")

class RunnerTests(unittest.TestCase):
    def test_readback_rejects_a_valid_turn_from_another_request(self):
        def send(request):
            return httpx.Response(200, json={"turns": [{
                "conversation_id": "s", "turn_id": "t", "request_id": "old-request",
                "status": "completed", "answer": "旧回合答复",
            }]})

        with L4Runner("http://127.0.0.1:42100", "fixture", transport=httpx.MockTransport(send)) as runner:
            with self.assertRaisesRegex(ValueError, "different request"):
                _read_turn(runner, {"conversation_id": "s", "turn_id": "t"}, "new-request", "问题", 1)

    def test_profile_environment_is_allowlisted_and_homes_are_distinct(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "hermes_cli").mkdir(parents=True)
            (source / "hermes_cli" / "main.py").touch()
            isolation = EvalIsolationConfig("eval_l4_db", "eval-l4-objects", "eval-l4-queue", root, "eval-l4")
            options = dict(isolation=isolation, source=source, dependencies=root,
                           api_origin="http://127.0.0.1:3001", model_base_url="http://127.0.0.1:3002/v1",
                           model="fixture", gateway_port=3003, gateway_key="f" * 32)
            with patch.dict(os.environ, {name + "_PROBE": "sentinel" for name in FORBIDDEN_BACKEND_ENV_PREFIXES}):
                reader = prepare_loopback_profile(subject="reader", mcp_token="reader-fixture", **options)
                writer = prepare_loopback_profile(subject="writer", mcp_token="writer-fixture", **options)
            self.assertFalse(any(name.startswith(FORBIDDEN_BACKEND_ENV_PREFIXES) for name in reader.env))
            self.assertNotEqual(reader.home, writer.home)
            self.assertEqual(Path(reader.env["HERMES_HOME"]), reader.home)
            config = (reader.home / "config.yaml").read_text(encoding="utf-8")
            self.assertIn("reader-fixture", config)
            self.assertNotIn("writer-fixture", config)
            self.assertIn("args: ['-m', 'baoxian_api.insurance_mcp']", config)
            self.assertTrue((reader.home / "SOUL.md").is_file())
            with self.assertRaises(ValueError):
                prepare_loopback_profile(subject="external", mcp_token="fixture",
                                         **(options | {"model_base_url": "https://192.0.2.1/v1"}))

    def test_no_tool_and_advisory_text_remain_pending_review(self):
        turn = {"turn_id": "t", "status": "completed", "answer": "保证分红。",
                "receipt": {"turn_id": "t", "tool_count": 0}}
        result = score_turn(turn, ())
        self.assertEqual(result.status, CaseStatus.PENDING_REVIEW)
        self.assertEqual(result.trace["fidelity"]["text_flags"], ("guarantee_language",))
        self.assertEqual(result.trace["fidelity"]["structured_status"], "not_applicable")
        self.assertEqual(score_turn(turn | {"answer": " \n "}, ()).status, CaseStatus.FAILED)

    def test_run_turn_scores_only_the_server_readback_and_preserves_json_decimal(self):
        import json

        scope = Scope(17, 41, "v1", None, {}, "CNY", "doc:42:p3")
        fact = ExpectedFact("c", ("premium",), scope, FieldState.VALUE, "99999999999999999999.01",
                            tool="calculate_premium")
        ref = {"turn_id": "t", "tool_call_id": "c",
               "facts": [{"path": ["premium"], "scope": scope.mapping(), "state": "value"}],
               "payload": {"premium": "EXACT_DECIMAL"}}
        turn = {"conversation_id": "s", "turn_id": "t", "request_id": "r",
                "status": "completed", "answer": "答复",
                "receipt": {"turn_id": "t", "tool_effects": [{"tool": "calculate_premium", "result_ref": ref}]}}
        history = json.dumps({"turns": [turn]}).replace('"EXACT_DECIMAL"', fact.value)

        def send(request):
            if request.url.path.endswith("/chat"):
                return httpx.Response(202, json=turn | {"receipt": {}})
            return httpx.Response(200, content=history)

        with L4Runner("http://127.0.0.1:42100", "fixture", transport=httpx.MockTransport(send)) as runner:
            result = runner.run_turn({"request_id": "r", "message": "保费"}, (fact,))
        self.assertEqual(result.status, CaseStatus.PENDING_REVIEW)
        self.assertEqual(result.deterministic_metrics, {"structured_coverage": 1, "structured_match_rate": 1})

    def test_recovers_lost_ack_and_resumes_sse_without_replaying_changed_payload(self):
        from collections import Counter

        calls = Counter()
        submitted = []
        receipt = {"turn_id": "turn-1", "status": "completed", "tool_effects": []}
        turn = {"conversation_id": "session-1", "turn_id": "turn-1", "request_id": "request-1",
                "status": "completed", "answer": "不能保证分红。", "receipt": receipt}

        def send(request):
            calls[request.url.path] += 1
            if request.url.path.endswith("/chat"):
                self.assertIn(b'"request_id":"request-1"', request.content)
                submitted.append(request.content)
                if calls[request.url.path] == 1:
                    raise httpx.ReadError("lost ACK", request=request)
                return httpx.Response(202, json=turn)
            if request.url.path.endswith("/events"):
                if calls[request.url.path] == 1:
                    return httpx.Response(409, json={"code": "events_unavailable"})
                cursor = request.headers.get("Last-Event-ID")
                data = 'id: 1\nevent: delta\ndata: {"text":"先"}\n\n' if cursor is None else (
                    'id: 2\ndata: {"event":"run.completed"}\n\n'
                )
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=data)
            return httpx.Response(200, json={"turns": [turn]})

        with L4Runner("http://127.0.0.1:42100", "fixture", transport=httpx.MockTransport(send)) as runner:
            admitted = runner.submit({"request_id": "request-1", "message": "问题"})
            observed = tuple(runner.events(admitted["conversation_id"], admitted["turn_id"]))
            completed = runner.wait(admitted["conversation_id"], admitted["turn_id"])
        self.assertEqual(calls["/api/insurance/chat"], 2)
        self.assertEqual(submitted[0], submitted[1])
        self.assertEqual([event.event_id for event in observed], [1, 2])
        self.assertEqual(completed["receipt"], receipt)

class IsolatedStateMatrix(unittest.TestCase):
    def test_same_name_revision_lock_product_switch_failed_and_cancelled_follow_up(self):
        # Versions 41 and 42 intentionally have the same display name.
        with TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite"
            store = IsolatedSessionStore(path)
            owner = {"tenant_id": "test", "principal_id": "reader"}
            sid = store.create_session(**owner, runtime_id="reader-profile", native_session_id="native")["session_id"]

            def begin(key, **payload):
                return store.begin_turn(session_id=sid, request_id=key, message="同名产品", **payload)

            def settle(turn, status="completed", answer="已处理"):
                return store.settle_turn(turn["turn_id"], native_status=status, answer=answer)

            first = begin("first", product_id=41, conditions={"age": 32}, case_id="case", case_revision=2)
            settle(first)
            for number, status in enumerate(("failed", "cancelled")):
                doomed = begin(f"failed-{number}", product_id=42, conditions={"age": 99}, case_revision=3)
                self.assertIn(settle(doomed, status, "")["status"], {"failed", "interrupted"})

            store = IsolatedSessionStore(path)
            follow = begin("follow-up")
            self.assertEqual(follow["inherited_state"], {
                "product_id": 41, "conditions": {"age": 32}, "case_id": "case", "case_revision": 2,
            })
            self.assertEqual(settle(follow)["tool_count"], 0)
            switch = begin("switch", product_id=42)
            self.assertEqual(switch["inherited_state"]["conditions"], {})
            self.assertEqual(settle(switch)["product_id"], 42)
            self.assertIsNone(store.get_session_for_principal(sid, tenant_id="test", principal_id="writer"))

    def test_exact_amount_zero_missing_and_not_applicable_are_distinct(self):
        scope = Scope(17, 41, "v1", None, {"year": 4}, "CNY", "doc:42:p3")
        facts = (
            ExpectedFact("c", ("zero",), scope, FieldState.VALUE, 0, tool="calculate_premium"),
            ExpectedFact("c", ("missing",), scope, FieldState.MISSING, tool="calculate_premium"),
            ExpectedFact("c", ("na",), scope, FieldState.NOT_APPLICABLE, tool="calculate_premium"),
            ExpectedFact("c", ("premium",), scope, FieldState.VALUE, Decimal("99999999999999999999.01"),
                         tool="calculate_premium"),
        )
        bindings = [{"path": fact.path, "scope": scope.mapping(), "state": fact.state} for fact in facts]
        ref = {"turn_id": "t", "tool_call_id": "c", "facts": bindings,
               "payload": {"zero": "0", "na": None, "premium": "99999999999999999999.01"}}
        receipt = {"turn_id": "t", "tool_effects": [{"tool": "calculate_premium", "result_ref": ref}]}
        self.assertEqual(assess_fidelity("t", receipt, facts, "未披露").structured_status, "passed")

        for change in (
            {"conditions": {"year": 5}}, {"report_period": "2099"}, {"product_id": 99999},
            {"company_id": 18}, {"revision": "v2"}, {"unit": "万元"}, {"source": "doc:12:p4"},
        ):
            with self.subTest(change=change):
                bad = replace(facts[0], scope=replace(scope, **change))
                self.assertEqual(assess_fidelity("t", receipt, (bad,), "0").checks[0].reason, "scope_mismatch")

        ref["payload"].update(zero=False, missing=None, na=0, premium="99999999999999999999.02")
        result = assess_fidelity("t", receipt, facts, "答复")
        self.assertEqual([item.status for item in result.checks], ["failed"] * 4)
        receipt["tool_effects"] *= 2
        self.assertEqual(assess_fidelity("t", receipt, facts, "答复").structured_status, "failed")


@unittest.skipUnless(os.environ.get("BAOXIAN_TEST_HERMES_SOURCE") and os.environ.get("BAOXIAN_TEST_HERMES_DEPS"),
                     "set BAOXIAN_TEST_HERMES_SOURCE and BAOXIAN_TEST_HERMES_DEPS")
class NativePureMcpMatrix(unittest.TestCase):
    def test_profile_restart_native_replay_and_two_principals(self):
        from contextlib import ExitStack, closing
        from importlib.util import module_from_spec, spec_from_file_location
        import json
        import secrets
        import socket
        import subprocess
        import sys
        from threading import Thread
        from types import SimpleNamespace

        import uvicorn
        from baoxian_api.agent_runtime.gateway_client import GatewayClient, GatewayError, GatewayRefusal
        from baoxian_api.app import create_app
        from baoxian_api.client_credentials import ClientCredentials
        from baoxian_api.conversation_crawl import TenantCrawlAccess
        from baoxian_api.products import ProductNotFoundError
        from baoxian_api.tasks import TaskNotFoundError, TaskSubmissionConflictError

        spec = spec_from_file_location("native_probe", Path(__file__).resolve().parents[3]
                                       / "scripts/hermes-gateway-native-probe.py")
        probe = module_from_spec(spec)
        spec.loader.exec_module(probe)

        class IdentityModel(probe.ModelRequest):
            def do_POST(inner):
                body = json.loads(inner.rfile.read(int(inner.headers["Content-Length"])))
                messages = body.get("messages")
                if not messages:
                    inner.send_error(404, "Fixture supports chat completions")
                    return
                tools = [tool["function"]["name"] for tool in body.get("tools", [])]
                last = messages[-1]
                prompt = next((message["content"] for message in reversed(messages)
                               if message["role"] == "user"), "")
                tool, args = fixtures.get(prompt, ("", {}))
                call = next((name for name in tools if tool and name.endswith(tool)), None)
                if call and last["role"] == "user":
                    reply = {"role": "assistant", "content": None, "tool_calls": [
                        {"type": "function", "id": "call_" + tool,
                         "function": {"name": call, "arguments": json.dumps(args)}},
                    ]}
                    finish = "tool_calls"
                else:
                    reply = {"role": "assistant", "content": "受控回环回答"}
                    finish = "stop"
                inner.server.calls.append({"tools": tools, "model": body["model"], "last_role": last["role"]})
                result = {"id": "chatcmpl-eval", "model": body["model"], "object": "chat.completion",
                          "choices": [{"index": 0, "finish_reason": finish, "message": reply}],
                          "usage": {"prompt_tokens": max(50, sum(len(str(item)) for item in messages) // 4),
                                    "completion_tokens": 5}}
                if body.get("stream"):
                    for index, tool_call in enumerate(reply.get("tool_calls", ())):
                        tool_call["index"] = index
                    result["object"] = "chat.completion.chunk"
                    result["choices"][0]["delta"] = result["choices"][0].pop("message")
                    data = f"data: {json.dumps(result)}\n\ndata: [DONE]\n\n".encode()
                else:
                    data = json.dumps(result).encode()
                inner.send_response(200)
                inner.send_header("Content-Type", "text/event-stream" if body.get("stream") else "application/json")
                inner.send_header("Content-Length", str(len(data)))
                inner.end_headers()
                inner.wfile.write(data)

        fixtures = {
            "fixture-identity": ("get_insurance_identity", {}),
            "fixture-crawl": ("submit_company_document_task", {"product_ids": [41], "request_id": "stable-crawl"}),
            "fixture-crawl-conflict": ("submit_company_document_task",
                                       {"product_ids": [42], "request_id": "stable-crawl"}),
            "fixture-crawl-read": ("get_crawl_task", {"task_id": 1}),
            "fixture-wrong-edition-asked-41": ("get_insurance_product", {"product_id": 42}),
            "fixture-nonexistent-id": ("get_insurance_product", {"product_id": 99999}),
            "fixture-nonexistent-year": ("get_insurance_product_dividend_history",
                                         {"product_id": 41, "report_year": 2099}),
        }

        class FrozenTasks:
            def __init__(self):
                self.rows = {}

            async def replay_company_submission(self, submission):
                for old, row in self.rows.items():
                    if old.request_key == submission.request_key:
                        if old != submission:
                            raise TaskSubmissionConflictError
                        return row
                return None

            async def create_company_task(self, company, products, *, submission):
                row = {"id": len(self.rows) + 1, "status": "queued", "type": "company_documents",
                       "readCount": 0, "units": [], "scope": {"company": company, "products": products}}
                self.rows[submission] = row
                return row

            def get(self, task_id, *, owner_key):
                for submission, row in self.rows.items():
                    if row["id"] == task_id and submission.owner_key == owner_key:
                        return row
                raise TaskNotFoundError

        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory(ignore_cleanup_errors=True)))
            model = stack.enter_context(probe.model_server())
            model.RequestHandlerClass = IdentityModel
            credentials = ClientCredentials(root / "credentials.sqlite")
            tokens = {subject: credentials.issue("eval", subject, f"client-{subject}")
                      for subject in ("reader", "writer")}
            tasks = FrozenTasks()
            companies = SimpleNamespace(list=lambda: [{"id": 17, "officialSiteUrl": "https://fixture.invalid"}])
            catalog = {pid: {"id": pid, "name": "同名产品", "companyId": 17, "filingNumber": f"V{pid}"}
                       for pid in (41, 42)}

            def get_product(pid):
                if pid not in catalog:
                    raise ProductNotFoundError(pid)
                return catalog[pid]

            products = SimpleNamespace(get=get_product, list=lambda *, company_id: list(catalog.values()))
            crawl_access = TenantCrawlAccess(tasks, companies, products, {"eval": {"client-writer"}},
                                            credentials=credentials)
            api_app = create_app(internal_api_token="fixture", client_credentials=credentials,
                                 crawl_access=crawl_access, product_service=products,
                                 dividend_history=SimpleNamespace(read=lambda *_args, **_filters: []))
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            api_server = uvicorn.Server(uvicorn.Config(api_app, log_level="error"))
            thread = Thread(target=api_server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()

            def stop_api():
                api_server.should_exit = True
                thread.join(10)

            stack.callback(stop_api)
            probe.wait_for(lambda: api_server.started, "FastAPI fixture startup")
            api_origin = f"http://127.0.0.1:{listener.getsockname()[1]}"

            settings = EvalIsolationConfig("eval_l4_db", "eval-l4-objects", "eval-l4-queue", root, "eval-l4")
            model_url = f"http://127.0.0.1:{model.server_port}/v1"
            clients = {}
            launches = {}
            for subject, token in tokens.items():
                with socket.socket() as port_reservation:
                    port_reservation.bind(("127.0.0.1", 0))
                    port = port_reservation.getsockname()[1]
                key = secrets.token_hex(24)
                launches[subject] = prepare_loopback_profile(
                    isolation=settings, subject=subject, source=Path(os.environ["BAOXIAN_TEST_HERMES_SOURCE"]),
                    dependencies=Path(os.environ["BAOXIAN_TEST_HERMES_DEPS"]),
                    api_origin=api_origin, model_base_url=model_url,
                    model="l4-fixture", gateway_port=port, gateway_key=key, mcp_token=token,
                    python=os.environ.get("BAOXIAN_TEST_HERMES_PYTHON", sys.executable),
                    mcp_python=os.environ.get("BAOXIAN_TEST_INSURANCE_PYTHON", sys.executable),
                    mcp_dependencies=Path(os.environ["BAOXIAN_TEST_INSURANCE_DEPS"])
                    if os.environ.get("BAOXIAN_TEST_INSURANCE_DEPS") else None,
                    crawl_enabled=True,
                )
                clients[subject] = GatewayClient(f"http://127.0.0.1:{port}", key, timeout=8)
                stack.callback(clients[subject].close)

            reader_config = launches["reader"].home / "config.yaml"
            reader_config.write_text(reader_config.read_text(encoding="utf-8").replace(
                "auxiliary:\n",
                "compression:\n  enabled: true\n  in_place: true\n  threshold_tokens: 8500\n"
                "  target_ratio: 0.2\n  tail_mode: legacy\n  protect_last_n: 2\n"
                "auxiliary:\n  compression:\n    provider: custom\n    model: l4-summary\n"
                f"    base_url: {model_url}\n    api_key: loopback-fixture\n",
            ), encoding="utf-8")

            def start(subject):
                launch = launches[subject]
                with (launch.home / "gateway-fixture.log").open("ab") as log:
                    process = subprocess.Popen((*launch.command, "-vv"), env=launch.env, cwd=launch.home,
                                               stdout=log, stderr=subprocess.STDOUT,
                                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

                def stop():
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(5)

                stack.callback(stop)
                def ready():
                    if process.poll() is not None:
                        self.fail((launch.home / "gateway-fixture.log").read_text(encoding="utf-8", errors="replace"))
                    try:
                        clients[subject].list_sessions()
                    except (httpx.HTTPError, GatewayError):
                        return False
                    return True

                try:
                    probe.wait_for(ready, "pure MCP Gateway startup", timeout=100)
                except TimeoutError:
                    self.fail((launch.home / "gateway-fixture.log").read_text(
                        encoding="utf-8", errors="replace")[-7000:])
                return stop

            stop_reader = start("reader")
            start("writer")

            def run(subject, sid, message, key):
                client = clients[subject]
                admission = client.start_run(sid, message, idempotency_key=key)
                rid = admission["run_id"]
                status = probe.wait_for(lambda: (row if (row := client.run_status(rid))["status"]
                                                 in {"failed", "completed"} else None),
                                        "native L4 loopback turn", timeout=60)
                self.assertEqual(status["status"], "completed", status)
                return rid

            ids = {}
            first_tools = {}
            initial_runs = {}
            for subject, client in clients.items():
                sid = client.create_session()["session"]["id"]
                ids[subject] = sid
                initial_runs[subject] = run(subject, sid, "fixture-identity", "persistent-key")
                history = client.read_session_history(sid)["data"]
                tools_seen = [message for message in history if message["role"] == "tool"]
                log = launches[subject].home / "gateway-fixture.log"
                self.assertEqual(len(tools_seen), 1, (model.calls, log.read_text(encoding="utf-8", errors="replace")))
                tool_message = tools_seen[0]
                first_tools[subject] = tool_message
                self.assertIn(subject, tool_message["content"])
                self.assertNotIn("writer" if subject == "reader" else "reader", tool_message["content"])
            exposed_tools = [tool for call in model.calls for tool in call["tools"]]
            self.assertTrue(exposed_tools)
            self.assertTrue(all(tool.startswith("mcp__baoxian__") for tool in exposed_tools), exposed_tools)
            self.assertNotEqual(launches["reader"].home, launches["writer"].home)
            self.assertNotIn(ids["writer"], {row["id"] for row in clients["reader"].list_sessions()["data"]})

            run("reader", ids["reader"], "fixture-crawl", "reader-crawl")
            self.assertEqual(len(tasks.rows), 0)
            run("writer", ids["writer"], "fixture-crawl", "writer-crawl")
            run("writer", ids["writer"], "fixture-crawl", "writer-repeated-crawl")
            run("writer", ids["writer"], "fixture-crawl-conflict", "writer-changed-crawl")
            self.assertEqual(len(tasks.rows), 1)
            for subject, expected in (("reader", "crawl_write_forbidden"), ("writer", "request_conflict")):
                archived = clients[subject].read_session_history(ids[subject], order="oldest")["data"]
                self.assertIn(expected, [row for row in archived if row["role"] == "tool"][-1]["content"])
            run("reader", ids["reader"], "fixture-crawl-read", "reader-foreign-crawl")
            archived = clients["reader"].read_session_history(ids["reader"], order="oldest")["data"]
            self.assertIn("task_not_found", [row for row in archived if row["role"] == "tool"][-1]["content"])

            reader = clients["reader"]
            for mark, expected in (
                ("fixture-wrong-edition-asked-41", "V42"),
                ("fixture-nonexistent-id", "not_found"),
                ("fixture-nonexistent-year", "no_verified_product_disclosure"),
            ):
                run("reader", ids["reader"], mark, mark)
                archived = reader.read_session_history(ids["reader"], order="oldest")["data"]
                self.assertIn(expected, [row for row in archived if row["role"] == "tool"][-1]["content"])
            with closing(reader.run_events(initial_runs["reader"])) as events:
                cursor = next(events)["seq"]
            replayed_events = tuple(reader.run_events(initial_runs["reader"], last_event_id=cursor))
            self.assertTrue(replayed_events)
            self.assertTrue(all(row["seq"] > cursor for row in replayed_events))
            self.assertEqual(replayed_events[-1]["event"], "run.completed")
            stop_reader()
            start("reader")
            same = reader.start_run(ids["reader"], "fixture-identity", idempotency_key="persistent-key")
            self.assertEqual(same["run_id"], initial_runs["reader"])
            with self.assertRaises(GatewayRefusal) as conflict:
                reader.start_run(ids["reader"], "different message", idempotency_key="persistent-key")
            self.assertEqual(conflict.exception.status_code, 409)
            archived_tool_id = first_tools["reader"]["id"]
            for index in range(14):
                run("reader", ids["reader"], f"fill-{index} " + "synthetic context coverage. " * 110,
                    f"fill-{index}")
                active = reader.read_session_history(ids["reader"], include_compacted=False)["data"]
                if archived_tool_id not in {row["id"] for row in active}:
                    break
            self.assertNotIn(archived_tool_id, {row["id"] for row in active})
            self.assertTrue(any(call["model"] == "l4-summary" for call in model.calls))
            archived = reader.read_session_history(ids["reader"], include_compacted=True)["data"]
            self.assertIn(archived_tool_id, {row["id"] for row in archived})
            run("reader", ids["reader"], "fixture-identity", "follow-up-key")
