from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.company_materials import CompanyMaterials
from baoxian_api.company_profile import CompanyProfile
from baoxian_api.insurance_conversation import ConversationTools
from test_company_materials_query import PATH, query_services
from test_dividend_queries import COMPANY_ID, companies


SOURCE = dict(kind='regulator', url='https://www.nfra.gov.cn/roster.pdf',
              capturedAt='2026-01-02T00:00:00Z', sha256='0' * 64, objectKey='internal')
LOOKUP = '/api/insurance/companies'


def fact_row(fact_id, company_id, kind, value, **dates):
    return dict(id=fact_id, revises_fact_id=None, company_id=company_id,
                fact=json.dumps(dict(kind=kind, value=value, locator='page 3', **dates)),
                source=json.dumps(SOURCE))


def profile_fixture(*rows):
    profile = CompanyProfile('mysql://unused/profile', AsyncMock())
    cursor = MagicMock()
    profile._connect = MagicMock()
    profile._connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor

    def select(query, params):
        if 'f.identifier_namespace' in query:
            cursor.fetchall.return_value = [row for row in rows if
                (value := json.loads(row['fact'])['value']).get('namespace') == params[0]
                and value['code'] == params[1]]
        elif "f.kind='legal_entity'" in query:
            cursor.fetchall.return_value = [row for row in rows if json.loads(row['fact'])['kind'] == 'legal_entity']
        elif 'WHERE company_id=' in query:
            cursor.fetchall.return_value = [row for row in rows if row['company_id'] == params[0]]

    cursor.execute.side_effect = select
    profile._get_company = lambda cursor, company_id, **kwargs: next(
        (company for company in companies().list() if company['id'] == company_id), {})
    return profile


class CompanyProfileLookupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.company_id = COMPANY_ID
        self.group_id = 72
        self.registry = companies()
        self.registry.list = lambda: [
            {'id': self.company_id, 'name': '友邦人寿保险有限公司', 'notes': 'operator-only'},
            {'id': self.group_id, 'name': '友邦保险集团有限公司'},
        ]
        key = '00003701'
        self.profile = profile_fixture(
            fact_row(1, self.company_id, 'identifier', dict(namespace='nfra_legal_entity', code='000037'),
                     observedOn='2025-06-30'),
            fact_row(2, self.company_id, 'identifier', dict(namespace='nfra_legal_entity', code='000037'),
                     observedOn='2025-12-31'),
            fact_row(3, self.group_id, 'identifier', dict(namespace='nfra_legal_entity', code='000004'),
                     observedOn='2025-12-31'),
            fact_row(4, self.group_id, 'identifier', dict(namespace='nfra_legal_entity', code='000037'),
                     validFrom='2020-01-01', validTo='2026-01-15', observedOn='2025-12-31'),
            fact_row(5, self.company_id, 'legal_entity',
                     dict(name='友邦人寿保险有限公司', aliases=['友邦人寿'], formerNames=['友邦旧名']),
                     observedOn='2025-12-31'),
            fact_row(6, self.company_id, 'institution',
                     dict(institutionKey=key, name='北京营业部', parentName='北京分公司', parentRegulatorCode=None),
                     validFrom='2020-01-01', validTo='2026-01-15', observedOn='2025-12-31'),
            fact_row(7, self.company_id, 'institution',
                     dict(institutionKey=key, name='北京营业部新址', parentRegulatorCode=None),
                     validFrom='2026-06-01', observedOn='2026-01-15'),
            fact_row(8, self.company_id, 'institution', dict(institutionKey='00003702', name='另一机构'),
                     observedOn='2026-01-15'),
            fact_row(9, self.group_id, 'identifier', dict(namespace='nfra_legal_entity', code='000037'),
                     observedOn='2025-12-31'),
        )
        products, documents, tasks, history = query_services()
        self.service = CompanyMaterials(self.registry, products, documents, tasks, history, profile=self.profile)
        creds = ClientCredentials(Path(self.enterContext(TemporaryDirectory())) / 'clients.sqlite3')
        token = creds.issue('tenant', 'principal', 'client')
        self.api = self.enterContext(TestClient(create_app(internal_api_token='test', client_credentials=creds,
                                                           company_service=self.registry,
                                                           company_materials=self.service),
                                                headers={'Authorization': f'Bearer {token}'}))

    def test_explicit_intervals_take_precedence_and_keep_unconfirmed_parent(self):
        profile = self.profile.read(self.company_id, as_of=date(2026, 1, 15), institution_key='00003701')
        self.assertEqual(profile['facts'], [])
        ended, = profile['expiredFacts']
        future, = profile['futureFacts']
        self.assertEqual((ended['id'], ended['temporalStatus']), (6, 'expired'))
        self.assertEqual((future['id'], future['temporalStatus']), (7, 'future'))
        self.assertEqual(ended['value']['parentName'], '北京分公司')
        self.assertIsNone(ended['value']['parentRegulatorCode'])
        self.assertEqual(profile['priorObservations'], [])

    def test_identifier_keeps_local_candidates_when_date_follows_roster(self):
        identify = self.profile.identify
        self.assertEqual(identify('nfra_legal_entity', '000037', as_of=date(2026, 1, 14)), [71, 72])
        self.assertEqual(identify('nfra_legal_entity', '000037', as_of=date(2026, 1, 15)), [71])
        self.assertEqual(identify('nfra_legal_entity', '37', as_of=date(2026, 1, 15)), [])

    async def test_publish_accepts_registered_official_host_and_rejects_untrusted_host(self):
        legal_name = '中国平安人寿保险股份有限公司'
        self.profile._get_company = lambda *args, **kwargs: {'name': legal_name}
        self.profile.storage.put_if_absent.return_value = True
        source = dict(SOURCE, kind='insurer', url='https://life.pingan.com/disclosure/2026.pdf')
        body = b'%PDF-1.7 pingan'
        source.update(sha256=sha256(body).hexdigest(), contentType='application/pdf')
        fact = dict(kind='legal_entity', locator='cover', value=dict(name=legal_name, aliases=['平安人寿']))
        await self.profile.publish(self.company_id, legal_name, source, body, [fact])
        self.profile.storage.put_if_absent.assert_awaited_once()
        for url in ('https://life.pingan.com.example.test/disclosure.pdf',
                    'https://www.aia.com.cn/disclosure.pdf'):
            with self.assertRaisesRegex(ValueError, 'verified public disclosure'):
                await self.profile.publish(self.company_id, legal_name, dict(source, url=url), body, [fact])
        with self.assertRaises(ValueError):
            await self.profile.publish(self.company_id, legal_name, source, body,
                                       [dict(fact, value=dict(name=legal_name, aliases='平安人寿'))])

    def test_tenant_code_search_shows_latest_point_evidence_and_distinct_legal_entities(self):
        self.assertEqual(self.api.get('/api/companies').status_code, 403)
        response = self.api.get(LOOKUP, params={'code': '000037', 'as_of': '2026-01-14'})
        self.assertEqual(response.status_code, 200, response.text)
        sub, group = response.json()['candidates']
        self.assertEqual((sub['company_id'], group['company_id']), (71, 72))
        observed, = sub['matches']
        self.assertEqual((observed['fact_id'], observed['observed_on'], observed['temporal_status']),
                         (2, '2025-12-31', 'prior_observation'))
        self.assertEqual(group['matches'][0]['temporal_status'], 'effective')
        self.assertEqual(observed['source_url'], SOURCE['url'])
        self.assertNotIn('objectKey', observed)
        for code, expected in [('000037', [71]), ('000004', [72]), ('37', [])]:
            result = self.api.get(LOOKUP, params={'code': code, 'as_of': '2026-01-15'}).json()
            self.assertEqual([row['company_id'] for row in result['candidates']], expected)

    def test_name_alias_and_dossier_institution_filter_are_available_to_agent_and_tenant(self):
        response = self.api.get(LOOKUP)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row['company_id'] for row in response.json()['candidates']], [71, 72])
        self.assertNotIn('operator-only', response.text)
        for name, expected in [('友邦', [71, 72]), ('友邦人寿', [71]), ('友邦旧名', [71])]:
            response = self.api.get(LOOKUP, params={'name': name, 'as_of': '2026-01-15'})
            self.assertEqual([row['company_id'] for row in response.json()['candidates']], expected)
        tools = ConversationTools(None, None, None, None, {}, company_materials=self.service)
        handlers = {tool['schema']['name']: tool['handler'] for tool in tools.definitions()}
        lookup = handlers['find_insurance_companies']({'name': '友邦旧名', 'as_of': '2026-01-15'})
        self.assertEqual(lookup['candidates'][0]['matches'][0]['kind'], 'former_name')
        query = {'view': 'dossier', 'institution_key': '00003701', 'as_of': '2026-01-15'}
        response = self.api.get(PATH, params=query)
        self.assertEqual(response.status_code, 200, response.text)
        dossier = handlers['get_insurance_company_materials']({'company_id': 71, 'query': query})
        self.assertEqual(dossier['profile'], response.json()['profile'])
        self.assertEqual(dossier['profile']['facts'], [])
        self.assertEqual({item['fact_id'] for item in dossier['citations'] if 'fact_id' in item}, {6, 7})
        self.assertEqual(self.api.get(PATH, params={'institution_key': '00003701'}).status_code, 400)
