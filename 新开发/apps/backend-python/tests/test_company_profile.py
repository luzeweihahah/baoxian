from datetime import date
from hashlib import sha256
import os
import unittest
from uuid import uuid4

from baoxian_api.companies import MySQLCompanyService
from baoxian_api.storage import MinioStorage


@unittest.skipUnless(os.environ.get('TEST_COMPANY_PROFILE_DATABASE_URL'),
                     'requires isolated MySQL and MinIO for company profiles')
class CompanyProfileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from baoxian_api.company_profile import CompanyProfile

        database_url = os.environ['TEST_COMPANY_PROFILE_DATABASE_URL']
        marker = uuid4().hex
        self.code = f'00{marker}'
        companies = MySQLCompanyService(database_url)
        self.company = companies.create({'name': f'保险法人-{marker}'})
        self.other = companies.create({'name': f'保险集团-{marker}'})
        endpoint = os.environ['TEST_COMPANY_PROFILE_MINIO_ENDPOINT']
        host, port = endpoint.split(':')
        self.storage = MinioStorage(host, int(port), False, os.environ['TEST_COMPANY_PROFILE_MINIO_ACCESS_KEY'],
                                    os.environ['TEST_COMPANY_PROFILE_MINIO_SECRET_KEY'], f'up09-{marker}')
        self.service = CompanyProfile(database_url, self.storage)
        self.addCleanup(self._remove_companies, companies)
        self.addCleanup(self._remove_objects)

    def _remove_companies(self, companies):
        with companies._connect() as connection, connection.cursor() as cursor:
            cursor.execute('DELETE FROM company WHERE id IN (%s, %s)', (self.company['id'], self.other['id']))

    def _remove_objects(self):
        client, bucket = self.storage.client, self.storage.bucket
        if client.bucket_exists(bucket):
            for item in client.list_objects(bucket, recursive=True):
                client.remove_object(bucket, item.object_name)
            client.remove_bucket(bucket)

    async def publish(self, *facts, company=None, body=b'%PDF-1.7 profile test', source_changes=None):
        company = company or self.company
        source = {
            'kind': 'regulator', 'url': 'https://www.nfra.gov.cn/test/profile.pdf',
            'capturedAt': '2026-03-01T00:00:00Z', 'publishedOn': '2026-02-28',
            'sha256': sha256(body).hexdigest(), 'contentType': 'application/pdf',
        }
        return await self.service.publish(company['id'], company['name'], {**source, **(source_changes or {})},
                                          body, facts)

    async def test_identifier_spaces_resolve_to_existing_legal_entity_and_repeat_is_idempotent(self):
        regulator = {'kind': 'identifier', 'observedOn': '2025-12-31', 'locator': 'PDF page 9, row 118',
                     'value': {'namespace': 'nfra_legal_entity', 'code': self.code}}
        other_market = {**regulator, 'value': {'namespace': 'hkex_security', 'code': self.code}}
        first = await self.publish(regulator)
        replay = await self.publish(regulator)
        await self.publish(other_market, company=self.other)

        self.assertEqual(first, replay)
        self.assertEqual(self.service.identify('nfra_legal_entity', self.code), [self.company['id']])
        self.assertEqual(self.service.identify('hkex_security', self.code), [self.other['id']])
        self.assertEqual(self.service.identify('nfra_legal_entity', self.code[2:]), [])
        lookup = self.service.identification_evidence('nfra_legal_entity', self.code, as_of=date(2026, 1, 15))
        self.assertEqual(list(lookup), [self.company['id']])
        row, retained, status = lookup[self.company['id']][0]
        self.assertEqual(row['id'], first[0])
        self.assertEqual((retained['value']['code'], status), (self.code, 'prior_observation'))
        profile = self.service.read(self.company['id'], as_of=date(2025, 12, 31))
        self.assertEqual(profile['company']['id'], self.company['id'])
        fact, = profile['facts']
        self.assertEqual(fact['temporalStatus'], 'observed')
        self.assertEqual(fact['locator'], 'PDF page 9, row 118')
        self.assertEqual((await self.service.read_original(self.company['id'], fact['id']))['body'],
                         b'%PDF-1.7 profile test')

    async def test_shareholdings_preserve_publication_and_observation_separately(self):
        def holding(holder, percent, observed):
            return {'kind': 'shareholding', 'locator': '第三节股东持股表',
                    'observedOn': observed, 'value': {'holder': holder, 'percent': percent, 'scope': 'direct'}}

        await self.publish(holding('股东甲', '68.37', '2025-03-31'),
                           holding('股东甲', '68.40', '2025-06-30'))
        await self.publish(holding('股东乙', '100', '2025-03-31'), company=self.other)
        march, = self.service.read(self.company['id'], as_of=date(2025, 3, 31))['facts']
        self.assertEqual(march['value']['percent'], '68.37')
        self.assertEqual(march['source']['publishedOn'], '2026-02-28')
        june = self.service.read(self.company['id'], as_of=date(2025, 6, 30))
        self.assertEqual(june['facts'][0]['value']['percent'], '68.40')
        self.assertEqual(june['priorObservations'][0]['value']['percent'], '68.37')
        self.assertEqual(self.service.read(self.other['id'])['facts'][0]['value']['percent'], '100')
        self.assertEqual(self.service.read(self.company['id'], as_of=date(2025, 7, 1))['facts'], [])
        self.assertEqual(june['coverage']['shareholding'], {'status': 'partial', 'retainedCount': 2})
        self.assertEqual(june['coverage']['institution'], {'status': 'unknown', 'retainedCount': 0})

    async def test_as_of_preserves_institution_validity_hierarchy_and_separate_exit_dates(self):
        key = '000031110101002'

        def institution(name, address, start, end=None, status='licensed'):
            return {'kind': 'institution', 'locator': '许可决定正文', 'validFrom': start, 'validTo': end,
                    'value': {'institutionKey': key, 'regulatorCode': key, 'name': name, 'address': address,
                              'level': 'marketing_service_department', 'parentName': '北京分公司',
                              'parentRegulatorCode': None, 'licenseStatus': status}}

        def event(kind, effective, **details):
            return {'kind': 'institution_event', 'locator': '许可决定变更事项',
                    'dates': {'effectiveOn': effective, 'approvedOn': '2025-05-10'},
                    'value': {'institutionKey': key, 'event': kind, **details}}

        await self.publish(
            institution('翠微路营销服务部', '旧址', '2024-01-01', '2025-06-01'),
            institution('崇文门营销服务部', '新址', '2025-06-01', '2025-10-01'),
            institution('崇文门营销服务部', '新址', '2025-10-01', status='revoked'),
            event('rename', '2025-06-01', previous='翠微路营销服务部', current='崇文门营销服务部'),
            event('relocation', '2025-06-01', previous='旧址', current='新址'),
            event('license_revocation', '2025-10-01'),
            event('cessation', None),
        )

        def read(on):
            return self.service.read(self.company['id'], as_of=on, institution_key=key)

        before, = read(date(2025, 5, 9))['facts']
        self.assertEqual(before['value']['address'], '旧址')
        self.assertEqual(before['value']['parentName'], '北京分公司')
        self.assertIsNone(before['value']['parentRegulatorCode'])
        after = read(date(2025, 6, 1))['facts']
        self.assertEqual(after[0]['value']['name'], '崇文门营销服务部')
        self.assertEqual(after[0]['value']['address'], '新址')
        self.assertEqual([row['value']['event'] for row in after[1:]], ['rename', 'relocation'])
        self.assertEqual(after[1]['temporalStatus'], 'effective_event')
        exit_day = read(date(2025, 10, 1))
        self.assertEqual(exit_day['facts'][0]['value']['licenseStatus'], 'revoked')
        self.assertEqual(exit_day['facts'][1]['value']['event'], 'license_revocation')
        self.assertEqual(exit_day['undatedFacts'][0]['value']['event'], 'cessation')
        self.assertEqual([row['value']['event'] for row in exit_day['priorEvents']], ['rename', 'relocation'])

    async def test_legal_profile_keeps_both_public_revisions_and_refuses_unverified_originals(self):
        profile = {'kind': 'legal_entity', 'observedOn': '2025-12-31', 'locator': '原件第 2 页',
                   'value': {'name': self.company['name'], 'registeredAddress': '旧址'}}
        first, = await self.publish(profile)
        second, = await self.publish({**profile, 'revisesFactId': first,
                                      'value': {**profile['value'], 'registeredAddress': '新址'}},
                                     body=b'%PDF-1.7 corrected')
        point = self.service.read(self.company['id'], as_of=date(2025, 12, 31))
        self.assertEqual([row['id'] for row in point['facts']], [second])
        self.assertEqual([row['id'] for row in point['supersededFacts']], [first])
        with self.assertRaisesRegex(ValueError, 'reviewed SHA-256'):
            await self.publish(profile, source_changes={'sha256': '0' * 64})
        with self.assertRaisesRegex(ValueError, 'verified public disclosure'):
            await self.publish(profile, source_changes={'url': 'https://xkz.nfra.gov.cn/bx/'})
        with self.assertRaises(LookupError):
            await self.service.read_original(self.other['id'], first)
        self.assertEqual((await self.service.read_original(self.company['id'], first))['body'],
                         b'%PDF-1.7 profile test')
