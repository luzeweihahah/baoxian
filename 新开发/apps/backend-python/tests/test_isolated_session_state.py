from pathlib import Path
import tempfile
import unittest

from baoxian_api.isolated_session_state import (
    IdempotencyConflictError,
    IsolatedSessionStore,
    TurnNotFoundError,
)


class IsolatedSessionStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = IsolatedSessionStore(Path(self._tmp.name) / "isolated_state.sqlite3")

    def tearDown(self):
        self._tmp.cleanup()

    def test_idempotency_conflict_409_and_native_run_recovery_key(self):
        session = self.store.create_session(
            tenant_id="t1", principal_id="u1", runtime_id="rt1", native_session_id="ns-1"
        )
        t1 = self.store.begin_turn(
            session_id=session["session_id"],
            request_id="req-1",
            message="查友邦产品",
        )
        # Same request_id + same payload replays same turn and same Hermes Idempotency-Key
        t1_replay = self.store.begin_turn(
            session_id=session["session_id"],
            request_id="req-1",
            message="查友邦产品",
        )
        self.assertEqual(t1["turn_id"], t1_replay["turn_id"])
        self.assertEqual(t1["idempotency_key"], t1_replay["idempotency_key"])

        # Same request_id + different payload raises 409 conflict
        with self.assertRaises(IdempotencyConflictError):
            self.store.begin_turn(
                session_id=session["session_id"],
                request_id="req-1",
                message="换个完全不同的问题",
            )

        # Native run confirmation lost -> recovery uses persisted idempotency_key and binds native_run_id
        self.assertIsNone(t1["native_run_id"])
        rec_key = self.store.replay_key_for_recovery(t1["turn_id"])
        self.assertEqual(rec_key, t1["idempotency_key"])
        bound = self.store.bind_native_run(t1["turn_id"], "run_hermes_001")
        self.assertEqual(bound["native_run_id"], "run_hermes_001")

    def test_no_tool_turn_settles_cleanly_and_preserves_case_revision_and_product_switch_reset(self):
        session = self.store.create_session(
            tenant_id="t1", principal_id="u1", runtime_id="rt1", native_session_id="ns-2"
        )
        # Turn 1: explicit case + revision + conditions
        t1 = self.store.begin_turn(
            session_id=session["session_id"],
            request_id="req-1",
            message="按方案试算",
            product_id=4,
            case_id="case-uuid-1",
            case_revision=2,
            conditions={"age": 30, "sex": "male"},
        )
        self.store.bind_native_run(t1["turn_id"], "run_1")
        self.store.record_tool_effect(
            t1["turn_id"],
            tool_name="search_insurance_scripts",
            script_hits=[{"script_code": "ILLUST_HOW_TO_READ", "version": 1}],
        )
        r1 = self.store.settle_turn(t1["turn_id"], native_status="completed", answer="已完成试算解读。")
        self.assertEqual(r1["status"], "completed")
        self.assertEqual(r1["case_revision"], 2)
        self.assertEqual(r1["script_hits"], [{"script_code": "ILLUST_HOW_TO_READ", "version": 1}])

        # Turn 2: no-tool Q&A settles cleanly and inherits last successful state
        t2 = self.store.begin_turn(
            session_id=session["session_id"],
            request_id="req-2",
            message="刚才说的现金价值是什么意思？",
        )
        self.assertEqual(t2["inherited_state"]["product_id"], 4)
        self.assertEqual(t2["inherited_state"]["conditions"], {"age": 30, "sex": "male"})
        self.assertEqual(t2["inherited_state"]["case_revision"], 2)
        self.store.bind_native_run(t2["turn_id"], "run_2")
        r2 = self.store.settle_turn(t2["turn_id"], native_status="completed", answer="现金价值即退保可退金额。")
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(r2["tool_count"], 0)

        # Turn 3: failed turn with crawl side-effect does NOT overwrite session state, keeps crawl_tasks in receipt
        t3 = self.store.begin_turn(
            session_id=session["session_id"],
            request_id="req-3",
            message="补采并换条件",
            conditions={"age": 45},
        )
        self.store.bind_native_run(t3["turn_id"], "run_3")
        crawl_key_a = self.store.stable_crawl_request_key(t3["turn_id"], [14, 4, 14])
        crawl_key_b = self.store.stable_crawl_request_key(t3["turn_id"], [4, 14])
        self.assertEqual(crawl_key_a, crawl_key_b)
        self.store.record_tool_effect(
            t3["turn_id"],
            tool_name="submit_company_document_task",
            crawl_task={"task_id": 99, "request_key": crawl_key_a, "status": "queued"},
        )
        r3 = self.store.settle_turn(t3["turn_id"], native_status="failed", answer="")
        self.assertEqual(r3["status"], "failed")
        self.assertEqual(r3["crawl_tasks"][0]["task_id"], 99)

        # Turn 4: switching product clears old conditions, and cross-principal lookup returns None
        t4 = self.store.begin_turn(
            session_id=session["session_id"],
            request_id="req-4",
            message="换成产品15看看",
            product_id=15,
        )
        self.assertEqual(t4["inherited_state"]["product_id"], 15)
        self.assertEqual(t4["inherited_state"]["conditions"], {})
        self.assertIsNone(self.store.get_session_for_principal(session["session_id"], tenant_id="t1", principal_id="u2"))
        self.assertIsNotNone(self.store.get_session_for_principal(session["session_id"], tenant_id="t1", principal_id="u1"))


if __name__ == "__main__":
    unittest.main()
