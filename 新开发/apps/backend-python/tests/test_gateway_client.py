import json
import unittest

import httpx

from baoxian_api.agent_runtime.gateway_client import (
    GatewayClient,
    GatewayConnectionUnavailable,
    GatewayReattachRequired,
    GatewayRefusal,
    GatewayServiceUnavailable,
)


class GatewayClientTests(unittest.TestCase):
    def client(self, handler, base_url="http://127.0.0.1:8765"):
        client = GatewayClient(base_url, "test-gateway-key", transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        return client

    def test_session_creation_and_native_idempotent_run_replay(self):
        requests = []

        def handle(request):
            requests.append(request)
            self.assertEqual(request.headers["Authorization"], "Bearer test-gateway-key")
            if request.url.path == "/api/sessions":
                self.assertEqual(json.loads(request.content), {"id": "session-root", "title": "试算"})
                return httpx.Response(201, json={"object": "hermes.session", "session": {"id": "session-root"}})
            self.assertEqual(request.url.path, "/v1/runs")
            self.assertEqual(request.headers["Idempotency-Key"], "request-1")
            self.assertEqual(json.loads(request.content), {"session_id": "session-root", "input": "续算"})
            replayed = len(requests) == 3
            return httpx.Response(
                202, json={"run_id": "run_1", "status": "completed" if replayed else "started", "replayed": replayed}
            )

        client = self.client(handle)
        self.assertEqual(client.create_session(session_id="session-root", title="试算")["session"]["id"], "session-root")
        first = client.start_run("session-root", "续算", idempotency_key="request-1")
        replay = client.start_run("session-root", "续算", idempotency_key="request-1")
        self.assertEqual([request.method for request in requests], ["POST", "POST", "POST"])
        self.assertEqual(first["run_id"], replay["run_id"])
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])

    def test_resumed_events_status_and_stop_use_the_same_native_run_id(self):
        seen = []

        def handle(request):
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/events"):
                self.assertEqual(request.headers["Accept"], "text/event-stream")
                self.assertEqual(request.headers["Last-Event-ID"], "6")
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream; charset=utf-8"},
                    text=(
                        ": open\r\n\r\n"
                        'data: {"event":"replay.truncated","oldest_retained_seq":8}\r\n\r\n'
                        'id: 8\r\ndata: {"event":"run.progress",\r\n'
                        'data: "run_id":"run_2","seq":8}\r\n\r\n: keepalive\r\n\r\n'
                    ),
                )
            if request.url.path.endswith("/stop"):
                self.assertEqual(request.content, b"")
                return httpx.Response(200, json={"run_id": "run_2", "status": "stopping"})
            return httpx.Response(200, json={"run_id": "run_2", "status": "unknown", "session_id": "session-tip"})

        client = self.client(handle)
        self.assertEqual(
            list(client.run_events("run_2", last_event_id=6)),
            [
                {"event": "replay.truncated", "oldest_retained_seq": 8},
                {"event": "run.progress", "run_id": "run_2", "seq": 8},
            ],
        )
        self.assertEqual(client.run_status("run_2")["status"], "unknown")
        self.assertEqual(client.stop_run("run_2")["status"], "stopping")
        self.assertEqual(
            seen, [("GET", "/v1/runs/run_2/events"), ("GET", "/v1/runs/run_2"), ("POST", "/v1/runs/run_2/stop")]
        )

    def test_archived_history_preserves_gateway_lineage_and_message_fields(self):
        history = {
            "object": "list",
            "session_id": "session-tip",
            "data": [{"id": 2, "session_id": "session-root", "role": "assistant", "content": "旧回合"}],
            "pagination": {"limit": 5, "offset": 2, "returned": 1, "order": "oldest"},
        }

        def handle(request):
            self.assertEqual(request.method, "GET")
            if request.url.path.endswith("/messages"):
                self.assertEqual(request.url.path, "/api/sessions/session-root/messages")
                self.assertEqual(dict(request.url.params), {
                    "include_compacted": "true", "limit": "5", "offset": "2", "order": "oldest",
                })
                return httpx.Response(200, json=history)
            self.assertEqual(request.url.path, "/api/sessions/session-root")
            return httpx.Response(200, json={"object": "hermes.session", "session": {"id": "session-root"}})

        client = self.client(handle)
        self.assertEqual(client.read_session("session-root")["session"]["id"], "session-root")
        self.assertEqual(client.read_session_history("session-root", limit=5, offset=2, order="oldest"), history)

    def test_native_refusal_queued_admission_and_http_outage_stay_distinct(self):
        responses = iter((
            (409, "idempotency_key_conflict", {}),
            (503, "admission_queued", {"x-should-retry": "false"}),
            (503, "gateway_draining", {"Retry-After": "1"}),
            (503, "session_db_unavailable", {}),
        ))
        requests = []

        def handle(request):
            requests.append(request)
            status, code, headers = next(responses)
            return httpx.Response(status, headers=headers, json={"error": {"code": code, "message": code}})

        client = self.client(handle)
        with self.assertRaises(GatewayRefusal) as refusal:
            client.start_run("session-root", "变更", idempotency_key="existing")
        self.assertEqual((refusal.exception.status_code, refusal.exception.code), (409, "idempotency_key_conflict"))
        with self.assertRaises(GatewayReattachRequired) as queued:
            client.start_run("session-root", "试算", idempotency_key="new")
        self.assertEqual((queued.exception.status_code, queued.exception.code), (503, "admission_queued"))
        with self.assertRaises(GatewayServiceUnavailable) as draining:
            client.start_run("session-root", "试算", idempotency_key="newer")
        self.assertEqual((draining.exception.code, draining.exception.retry_after), ("gateway_draining", "1"))
        with self.assertRaises(GatewayServiceUnavailable) as storage:
            client.read_session("session-root")
        self.assertEqual(storage.exception.code, "session_db_unavailable")
        self.assertEqual(len(requests), 4)

    def test_connection_outage_has_no_native_response_and_does_not_resubmit(self):
        def handle(request):
            calls.append(request)
            raise httpx.ReadTimeout("timeout", request=request)

        calls = []
        client = self.client(handle)
        with self.assertRaises(GatewayConnectionUnavailable):
            client.start_run("session-root", "试算", idempotency_key="request-1")
        self.assertEqual(len(calls), 1)

    def test_loopback_validation_missing_auth_and_redirects(self):
        def unexpected(request):
            self.fail(f"Unexpected request to {request.url}")

        for endpoint in (
            "http://example.com", "http://127.0.0.1.example.com",
            "http://127.0.0.1@192.0.2.1", "http://[::ffff:192.0.2.1]",
            "http://0.0.0.0:1234", "http://127.0.0.1:0", "http://127.0.0.1/path",
            "http://localhost?next=https://example.com", "file:///tmp/gateway", "http://[::1%25eth0]",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                self.client(unexpected, endpoint)
        for api_key in ("", "token\n", "Bearer token"):
            with self.subTest(api_key=api_key), self.assertRaises(ValueError):
                GatewayClient("http://127.0.0.1", api_key, transport=httpx.MockTransport(unexpected))
        for endpoint, host in (("http://localhost:8765", "127.0.0.1"), ("http://[::1]:8765", "::1")):
            with self.subTest(endpoint=endpoint):
                def redirect(request):
                    self.assertEqual(request.url.host, host)
                    self.assertEqual(request.headers["Authorization"], "Bearer test-gateway-key")
                    return httpx.Response(307, headers={"Location": "http://example.com/"})

                with self.assertRaises(GatewayRefusal) as refusal:
                    self.client(redirect, endpoint).read_session("root")
                self.assertEqual(refusal.exception.status_code, 307)

        client = self.client(unexpected)
        for invalid in ("..", ".", "root/child", "root\\child"):
            with self.subTest(session_id=invalid), self.assertRaises(ValueError):
                client.read_session(invalid)
        with self.assertRaises(ValueError):
            client.start_run("root", "试算", idempotency_key="invalid key")

    def test_native_unauthorized_code_is_available_to_the_caller(self):
        client = self.client(lambda request: httpx.Response(401, json={
            "error": {"message": "Invalid gateway API key (API_SERVER_KEY)", "code": "gateway_auth_failed"},
        }))
        with self.assertRaises(GatewayRefusal) as refusal:
            client.read_session("session-root")
        self.assertEqual((refusal.exception.status_code, refusal.exception.code), (401, "gateway_auth_failed"))

    def test_session_listing_and_run_instructions_use_native_fields(self):
        def handle(request):
            if request.url.path == "/api/sessions":
                self.assertEqual(request.method, "GET")
                self.assertEqual(dict(request.url.params), {"limit": "25", "offset": "50", "source": "api_server"})
                return httpx.Response(200, json={"object": "list", "data": [{"id": "root"}], "has_more": False})
            self.assertEqual(json.loads(request.content), {
                "session_id": "root", "input": "试算", "instructions": "使用已确认的条件",
            })
            return httpx.Response(202, json={"run_id": "run_4", "status": "started", "replayed": False})

        client = self.client(handle)
        self.assertEqual(client.list_sessions(limit=25, offset=50, source="api_server")["data"], [{"id": "root"}])
        self.assertEqual(
            client.start_run("root", "试算", idempotency_key="req-4", instructions="使用已确认的条件")["run_id"],
            "run_4",
        )
