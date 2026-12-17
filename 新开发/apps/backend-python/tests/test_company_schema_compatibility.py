import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
from pymysql.err import OperationalError, ProgrammingError

from baoxian_api.app import create_app
from baoxian_api.companies import MySQLCompanyService
from baoxian_api.company_materials import CompanyMaterials
from baoxian_api.company_profile import CompanyProfile, CompanyProfileUnavailable
from baoxian_api.dividend.history_store import MySQLDividendHistory
from baoxian_api.insurance_conversation import ConversationService
from test_company_materials_query import ORIGINAL, PATH, QueryRunner, query_services
from test_dividend_queries import COMPANY_ID, companies


class LegacyCompanyMaterialsTests(TestCase):
    def setUp(self):
        products, documents, tasks, _ = query_services()
        self.profile_cursor = MagicMock()
        self.profile_cursor.fetchone.return_value = {'id': COMPANY_ID}
        self.history_cursor = MagicMock()
        self.profile = CompanyProfile('mysql://unused')
        self.profile._company = lambda row: row
        self.history = MySQLDividendHistory('mysql://unused')
        for service, cursor in ((self.profile, self.profile_cursor), (self.history, self.history_cursor)):
            service._connect = MagicMock()
            service._connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        materials = CompanyMaterials(companies(), products, documents, tasks, self.history, profile=self.profile)
        runner = QueryRunner({'view': 'dossier'})
        root = self.enterContext(TemporaryDirectory())
        conversation = ConversationService(Path(root), runner, runner, company_materials=materials)
        app = create_app(internal_api_token='test', company_materials=materials, conversation_service=conversation)
        self.api = self.enterContext(TestClient(app, headers={'Authorization': 'Bearer test'}))

    def test_missing_profile_table_keeps_dossier_and_agent_turn_available(self):
        missing = ProgrammingError(1146, "Table 'test.company_profile_fact' doesn't exist")
        self.profile_cursor.execute.side_effect = [None, missing, None, missing, missing]
        result = self.api.get(PATH, params={'view': 'dossier'})
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertEqual(payload['profile']['code'], 'company_profile_unavailable')
        self.assertEqual(payload['dividend_statistics']['groups'], [])
        self.assertTrue(payload['product_archive']['series'])
        turn = self.api.post('/api/insurance/chat', json={'request_id': 'legacy', 'message': '查看全景'})
        self.assertEqual(turn.status_code, 200, turn.text)
        self.assertEqual(json.loads(turn.json()['answer']), payload)
        original = self.api.get(f'{PATH}/profile-originals/1')
        self.assertEqual(original.status_code, 503, original.text)
        self.assertEqual(original.json()['code'], 'company_profile_unavailable')

    def test_missing_dividend_tables_keep_other_materials_and_originals_readable(self):
        self.history_cursor.execute.side_effect = ProgrammingError(
            1146, "Table 'test.dividend_snapshot' doesn't exist")
        response = self.api.get(PATH)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        dividend, = [scope for scope in payload['coverage']['scopes'] if scope['category'] == 'dividend']
        self.assertEqual(dividend['status'], 'unavailable')
        self.assertEqual(dividend['code'], 'dividend_history_unavailable')
        self.assertTrue(payload['product_archive']['series'])
        self.assertEqual(self.api.get(f'{PATH}/originals/52').content, ORIGINAL)
        dossier = self.api.get(PATH, params={'view': 'dossier'})
        self.assertEqual(dossier.status_code, 200, dossier.text)
        self.assertEqual(dossier.json()['dividend_statistics']['code'], 'dividend_history_unavailable')
        exact = self.api.get(PATH, params={'dividend_snapshot_id': 12})
        self.assertEqual(exact.status_code, 200, exact.text)
        self.assertEqual(exact.json()['coverage']['scopes'][0]['code'], 'dividend_history_unavailable')
        original = self.api.get(f'{PATH}/dividend-originals/12')
        self.assertEqual(original.status_code, 503, original.text)
        self.assertEqual(original.json()['code'], 'dividend_history_unavailable')

    def test_other_database_errors_propagate_with_original_diagnostic(self):
        missing_base = ProgrammingError(1146, "Table 'test.company' doesn't exist")
        missing_column = ProgrammingError(1054, 'Unknown profile column')
        disconnected = OperationalError(2013, 'Lost connection during query')
        self.profile_cursor.execute.side_effect = missing_base
        with self.assertRaises(ProgrammingError) as error:
            self.api.get(PATH, params={'view': 'dossier'})
        self.assertIs(error.exception, missing_base)
        self.profile_cursor.execute.side_effect = [None, missing_column]
        with self.assertRaises(ProgrammingError) as error:
            self.api.get(PATH, params={'view': 'dossier'})
        self.assertIs(error.exception, missing_column)
        self.history_cursor.execute.side_effect = disconnected
        with self.assertRaises(OperationalError) as error:
            self.api.get(PATH)
        self.assertIs(error.exception, disconnected)


class InitializedCompanyMaterialsTests(TestCase):
    @skipUnless(os.environ.get('TEST_COMPANY_SCHEMA_LEGACY_URL'), 'requires an isolated unmigrated product schema')
    def test_legacy_schema_retains_other_sections(self):
        database_url = os.environ['TEST_COMPANY_SCHEMA_LEGACY_URL']
        companies = MySQLCompanyService(database_url)
        company_id = companies.create({'name': f'Isolated legacy test {uuid4().hex}'})['id']
        self.addCleanup(self.remove_records, companies, company_id)
        products, documents, _, _ = query_services()
        products.list_catalog_products = lambda *args, **kwargs: []
        history = MySQLDividendHistory(database_url)
        materials = CompanyMaterials.from_env({'DATABASE_URL': database_url}, companies, products, documents,
                                             None, history)
        with self.assertRaises(CompanyProfileUnavailable) as error:
            materials.dossier.profile.identify('nfra_legal_entity', '000001')
        self.assertEqual(error.exception.__cause__.args[0], 1146)
        app = create_app(internal_api_token='test', company_materials=materials)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            path = f'/api/insurance/companies/{company_id}/materials'
            response = api.get(path, params={'view': 'dossier'})
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body['profile']['code'], 'company_profile_unavailable')
            self.assertEqual(body['dividend_statistics']['code'], 'dividend_history_unavailable')
            self.assertEqual(body['product_archive']['series'], [])
            self.assertEqual(body['quarters'], [])

    @skipUnless(os.environ.get('TEST_COMPANY_SCHEMA_FRESH_URL'), 'requires a fresh isolated Docker product schema')
    def test_empty_volume_matches_migrations(self):
        self.verify_initialized_schema(os.environ['TEST_COMPANY_SCHEMA_FRESH_URL'])

    @skipUnless(os.environ.get('TEST_COMPANY_SCHEMA_MIGRATED_URL'), 'requires an isolated migrated product schema')
    def test_existing_schema_after_migrations(self):
        self.verify_initialized_schema(os.environ['TEST_COMPANY_SCHEMA_MIGRATED_URL'])

    def verify_initialized_schema(self, database_url):
        companies = MySQLCompanyService(database_url)
        company = companies.create({'name': f'Isolated schema test {uuid4().hex}'})
        company_id = company['id']
        products, documents, _, _ = query_services()
        products.list_catalog_products = lambda *args, **kwargs: []
        history = MySQLDividendHistory(database_url)
        materials = CompanyMaterials.from_env({'DATABASE_URL': database_url}, companies, products, documents,
                                             None, history)
        self.addCleanup(self.remove_records, companies, company_id)
        app = create_app(internal_api_token='test', company_materials=materials)
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as api:
            path = f'/api/insurance/companies/{company_id}/materials'
            default = api.get(path)
            self.assertEqual(default.status_code, 200, default.text)
            scope, = [scope for scope in default.json()['coverage']['scopes'] if scope['category'] == 'dividend']
            self.assertEqual(scope['status'], 'coverage_unknown')
            dossier = api.get(path, params={'view': 'dossier'})
            self.assertEqual(dossier.status_code, 200, dossier.text)
            self.assertEqual(dossier.json()['profile']['facts'], [])
            self.assertEqual(dossier.json()['dividend_statistics']['groups'], [])
        # 005 permits a new association revision for the same source content.
        source = {'sha256': 'f' * 64}
        first = history.publish(company_id, 'sample', source, [], [])
        revised = history.publish(company_id, 'sample', source, [], [{'productIds': [1]}])
        self.assertEqual((first['version'], revised['version']), (1, 2))
        self.assertEqual([row['version'] for row in history.read(company_id, history=True)], [2, 1])

    @staticmethod
    def remove_records(companies, company_id):
        with companies._connect() as connection, connection.cursor() as cursor:
            # A failed initialization test may have neither dividend table.
            cursor.execute("SHOW TABLES LIKE 'dividend_snapshot'")
            if cursor.fetchone():
                cursor.execute('''DELETE s FROM dividend_snapshot s JOIN dividend_disclosure d
                    ON s.disclosure_id=d.id WHERE d.company_id=%s''', (company_id,))
                cursor.execute('DELETE FROM dividend_disclosure WHERE company_id=%s', (company_id,))
            cursor.execute('DELETE FROM company WHERE id=%s', (company_id,))
