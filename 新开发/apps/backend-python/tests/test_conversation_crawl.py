import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.insurance_conversation import ConversationTools
from test_insurance_conversation import Products


class CrawlProducts(Products):
    def get(self, product_id):
        return {**super().get(product_id), 'companyId': 7 if product_id == 382 else 8}


class ConversationCrawlTests(unittest.TestCase):
    def test_user_tools_exclude_ingestion(self):
        tools = ConversationTools(CrawlProducts(), None, None, None, {})
        names = {item['schema']['name'] for item in tools.definitions()}
        self.assertFalse({'submit_company_document_task', 'get_crawl_task'} & names)
        self.assertNotIn('crawl_tasks', tools.receipt())


class TenantCrawlTests(unittest.TestCase):
    def test_even_authorized_tenant_has_no_ingestion_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = ClientCredentials(Path(directory) / 'credentials.sqlite3')
            token = credentials.issue('a', 'owner', 'web')
            app = create_app(internal_api_token='admin', client_credentials=credentials)
            with TestClient(app, headers={'Authorization': f'Bearer {token}'}) as api:
                response = api.post('/api/insurance/crawl-tasks',
                                    json={'product_ids': [382], 'request_id': 'fixture-1'})
                self.assertIn(response.status_code, (403, 404))
