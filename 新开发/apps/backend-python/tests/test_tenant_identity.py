from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials, main as manage_credentials
from baoxian_api.main import build_from_env


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def read_identity(client, token, **kwargs):
    return client.get("/api/insurance/identity", headers=bearer(token), **kwargs)


def app_config(database):
    return {
        "INTERNAL_API_TOKEN": "internal-test",
        "DATABASE_URL": "mysql://127.0.0.1:1/product",
        "CRAWL_DATABASE_URL": "mysql://127.0.0.1:1/crawl",
        "REDIS_URL": "redis://127.0.0.1:1",
        "INSURANCE_IDENTITY_DB": str(database),
    }


class TenantIdentityTests(unittest.TestCase):
    def test_api_does_not_initialize_a_configured_credential_file(self):
        with TemporaryDirectory() as directory:
            credentials = Path(directory) / "clients.sqlite3"
            with self.assertRaisesRegex(ValueError, "INSURANCE_IDENTITY_DB"):
                build_from_env(app_config(credentials))
            self.assertFalse(credentials.exists())

    def test_management_identity_is_available_without_tenant_configuration(self):
        client = TestClient(create_app(internal_api_token="internal-test"))
        response = read_identity(client, "internal-test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "kind": "management",
            "tenant_id": None,
            "principal_id": "internal-admin",
            "client_id": None,
            "scopes": ["management"],
        })


class ClientCredentialsTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = Path(directory) / "clients # 测试.sqlite3"
        self.store = ClientCredentials(self.db)
        self.workbuddy = self.manage("issue", "A", "workbuddy", "--principal", "person-a")
        self.web = self.manage("issue", "A", "web", "--principal", "person-a")
        self.other = self.manage("issue", "B", "workbuddy", "--principal", "person-b")
        self.client = TestClient(build_from_env(app_config(self.db)))
        self.addCleanup(self.client.close)

    def manage(self, *command):
        with redirect_stdout(StringIO()) as stdout:
            manage_credentials(["--db", str(self.db), *command])
        return stdout.getvalue().strip()

    def assert_identity(self, token, tenant, principal, client_id, client=None):
        response = read_identity(client or self.client, token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "kind": "tenant",
            "tenant_id": tenant,
            "principal_id": principal,
            "client_id": client_id,
            "scopes": ["identity:read", "insurance:calculate"],
        })
        return response.json()

    def test_each_client_resolves_to_its_bound_subject_after_restart(self):
        before = self.db.read_bytes()
        tokens = (self.workbuddy, self.web, self.other)
        self.assertEqual(len(set(tokens)), 3)
        for token in tokens:
            self.assertFalse(token.encode() in before, "credential file contains a plaintext token")
        self.assert_identity(self.workbuddy, "A", "person-a", "workbuddy")
        self.assert_identity(self.web, "A", "person-a", "web")
        restarted = TestClient(build_from_env(app_config(self.db)))
        self.addCleanup(restarted.close)
        self.assert_identity(self.other, "B", "person-b", "workbuddy", client=restarted)
        self.assertTrue(self.db.read_bytes() == before, "identity requests changed the credential file")

    def test_wrong_expired_revoked_and_rotated_credentials(self):
        before = self.assert_identity(self.workbuddy, "A", "person-a", "workbuddy")
        self.assertEqual(read_identity(self.client, "bxclient_" + "0" * 64).status_code, 401)
        self.assertEqual(self.client.get("/api/insurance/identity").status_code, 401)

        with patch("baoxian_api.client_credentials.time.time", return_value=100):
            expired = self.manage("issue", "A", "expired", "--principal", "person-a", "--expires-in", "60")
        self.assertEqual(read_identity(self.client, expired).status_code, 401)

        with self.assertRaisesRegex(ValueError, "客户端已存在"):
            self.store.issue("A", "person-b", "workbuddy")
        self.assertEqual(self.assert_identity(self.workbuddy, "A", "person-a", "workbuddy"), before)

        rotated = self.manage("rotate", "A", "workbuddy")
        self.assertEqual(read_identity(self.client, self.workbuddy).status_code, 401)
        self.assertEqual(self.assert_identity(rotated, "A", "person-a", "workbuddy"), before)
        self.manage("revoke", "A", "web")
        self.assertEqual(read_identity(self.client, self.web).status_code, 401)
        self.assert_identity(rotated, "A", "person-a", "workbuddy")
        self.assert_identity(self.other, "B", "person-b", "workbuddy")

    def test_client_token_cannot_be_configured_as_management_token(self):
        with self.assertRaisesRegex(ValueError, "INTERNAL_API_TOKEN"):
            create_app(internal_api_token=self.workbuddy, client_credentials=self.store)

    def test_resource_routes_use_credential_identity_and_deny_management_side_effects(self):
        rules = object()
        reader = AsyncMock(return_value=rules)
        refresh = Mock(check=AsyncMock(return_value={"created": []}))
        conversations = Mock()
        client = TestClient(create_app(
            internal_api_token="internal-test", client_credentials=self.store,
            illustration_reader=reader, refresh_scheduler=refresh, conversation_service=conversations,
        ))
        self.addCleanup(client.close)
        headers = bearer(self.workbuddy)
        before = self.db.read_bytes()
        self.assertEqual(client.get("/api/insurance/identity", headers=headers, params={"tenant_id": "B"}).status_code, 403)
        self.assertEqual(client.get("/api/insurance/identity", headers={**headers, "X-Tenant-Id": "B"}).status_code, 403)
        self.assertEqual(client.get("/api/insurance/conversations", headers=headers).status_code, 403)
        self.assertEqual(client.post("/api/index-refresh/check", headers=headers).status_code, 403)
        self.assertEqual(client.get("/api/system", headers=headers).status_code, 403)
        refresh.check.assert_not_called()
        conversations.list.assert_not_called()

        request = {"age": 40, "sex": "male", "payment_years": 10, "annual_premium": "10000"}
        url = "/api/products/17/illustration/premium"
        with patch("baoxian_api.app.calculate_premium", return_value=(None, {"status": "calculated"})) as calculate:
            self.assertEqual(client.post(url, headers=headers, json={**request, "tenant_id": "B"}).status_code, 400)
            reader.assert_not_called()
            calculate.assert_not_called()
            response = client.post(url, headers=headers, json=request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "calculated"})
        reader.assert_awaited_once_with(17)
        self.assertEqual(calculate.call_args.args[:2], (17, rules))
        self.assertTrue(self.db.read_bytes() == before, "business requests changed the credential file")
