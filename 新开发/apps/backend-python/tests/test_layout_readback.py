"""Opt-in long-table HTTP and reader regression against isolated MySQL and MinIO."""
import asyncio
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import os
from statistics import median
from time import perf_counter
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from baoxian_api import numeric_artifacts
from baoxian_api.app import create_app
from baoxian_api.documents import DocumentService
from baoxian_api.illustration import prepare_reader
from baoxian_api.numeric_artifacts import NumericTableArtifactRepository
from baoxian_api.numeric_contract import canonical_json, digest
from baoxian_api.storage import MinioStorage
from test_numeric_contract import publication
from test_numeric_pdf_layout import pdf_with_content, text_at


def long_table_pdf():
    rows, columns = 40, 10
    commands = [f'30 {y} m 530 {y} l' for y in range(10, 10 + 12 * (rows + 1), 12)]
    commands += [f'{x} 10 m {x} {10 + 12 * rows} l' for x in range(30, 30 + 50 * (columns + 1), 50)]
    commands += ['S']
    commands += [text_at(35 + 50 * x, 13 + 12 * y, '12.50') for y in range(rows) for x in range(columns)]
    page = PdfReader(BytesIO(pdf_with_content('\n'.join(commands).encode(), width=560, height=520))).pages[0]
    writer = PdfWriter()
    for _ in range(12):
        writer.add_page(page)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def rate_publication(layout, product_id, document_id):
    source, _, result = publication()
    source.update(product_id=product_id, document_id=document_id, source_sha256=layout['source_sha256'])
    body = canonical_json(layout)
    snapshot = digest(body)
    source.update(layout_sha256=snapshot, layout_revision_id=snapshot)
    result.update(source_sha256=layout['source_sha256'], document_version_id=layout['document_version_id'],
                  version_id=snapshot, document_type='premium_rate')
    segment = result['segments'][0]
    measure = segment['measure']
    measure.update(quantity='annual_premium')
    coords = {'age': 34, 'sex': 'female', 'payment_years': 3}
    segment.update(conditions=coords, regions=[])
    template, = result['observations']
    result['observations'] = observations = []
    for i, table in enumerate(layout['tables']):
        table_id, page = table['table_id'], table['page']
        rows, columns = table['row_count'], table['column_count']
        segment['regions'].append({'table_id': table_id, 'rows': [0, rows], 'columns': [0, columns],
                                   'exclude_rows': []})
        for y, row in enumerate(table['grid']):
            for x, slot in enumerate(row):
                raw = slot[0]
                observations.append(dict(template, region_index=i, raw=raw, value=raw,
                                         measure=measure, direction={'from': 'sum_assured', 'to': 'annual_premium'},
                                         source={'table_id': table_id, 'page': page, 'row': y, 'column': x},
                                         conditions=coords if not observations else {**coords, 'age': 130}))
    return source, body, result


@unittest.skipUnless(os.getenv('TEST_LAYOUT_READBACK'), 'requires isolated MySQL and MinIO')
class LayoutReadbackTests(unittest.TestCase):
    def setUp(self):
        self.token = {'Authorization': 'Bearer isolated-layout-token'}
        self.database = os.environ['TEST_DATABASE_URL']
        self.storage_args = (os.environ['MINIO_ENDPOINT'], int(os.environ['MINIO_PORT']), False,
                             os.environ['MINIO_ACCESS_KEY'], os.environ['MINIO_SECRET_KEY'], 'layout-test-' + uuid4().hex)
        self.writer = MinioStorage(*self.storage_args)
        self.addCleanup(self.remove_bucket)
        self.storage = MinioStorage(*self.storage_args)
        self.documents = DocumentService(self.database, os.environ['TEST_CRAWL_DATABASE_URL'], self.storage)
        self.addCleanup(self.remove_rows)
        self.company_id = self.sql('INSERT INTO company(name) VALUES (%s)', ('Layout test ' + uuid4().hex,))
        self.product_id = self.sql("""
            INSERT INTO product(company_id,name,normalized_name,sales_status,status_fetched_at,
                                source_url,category_code,category_name)
            VALUES (%s,'Layout test','Layout test','on_sale',NOW(),'https://example.invalid','test','test')
            """, (self.company_id,))
        self.pdf = long_table_pdf()
        self.source_hash = sha256(self.pdf).hexdigest()
        self.original_key = f'documents/{self.source_hash}.pdf'
        asyncio.run(self.writer.put(self.original_key, self.pdf, 'application/pdf'))
        self.document_id = self.sql("""
            INSERT INTO document(product_id,type,mime_type,sha256,storage_key,size)
            VALUES (%s,'rate_table','application/pdf',%s,%s,%s)
            """, (self.product_id, self.source_hash, self.original_key, len(self.pdf)))
        self.saved = f'/api/documents/{self.document_id}/saved-layout'
        self.instant = f'/api/documents/{self.document_id}/layout'
        self.premium = f'/api/products/{self.product_id}/illustration/premium'
        self.conditions = {'sex': 'female', 'age': 34, 'payment_years': 3, 'basic_amount': '10000'}
        self.reader = prepare_reader(self.documents, self.database, include_formulas=False)
        self.client = self.enterContext(TestClient(create_app(internal_api_token='isolated-layout-token',
                                                              document_service=self.documents,
                                                              illustration_reader=self.reader)))

    def sql(self, statement, params):
        with self.documents.product._connect() as connection, connection.cursor() as cursor:
            cursor.execute(statement, params)
            connection.commit()
            return cursor.lastrowid

    def remove_rows(self):
        if hasattr(self, 'product_id'):
            for table in ('numeric_table_artifact', 'document'):
                self.sql(f'DELETE FROM {table} WHERE product_id=%s', (self.product_id,))
            self.sql('DELETE FROM product WHERE id=%s', (self.product_id,))
        if hasattr(self, 'company_id'):
            self.sql('DELETE FROM company WHERE id=%s', (self.company_id,))

    def remove_bucket(self):
        client, bucket = self.writer.client, self.writer.bucket
        if client.bucket_exists(bucket):
            for obj in client.list_objects(bucket, recursive=True):
                client.remove_object(bucket, obj.object_name)
            client.remove_bucket(bucket)

    def timing(self, request, repeats):
        responses, milliseconds = [], []
        for _ in range(repeats):
            start = perf_counter()
            responses.append(request())
            milliseconds.append((perf_counter() - start) * 1000)
        return responses, [round(milliseconds[0], 1), round(median(milliseconds[1:]), 1)]

    def test_saved_and_trial_reads_preserve_values_and_reduce_object_operations(self):
        publish = self.client.post(self.saved, headers=self.token)
        self.assertEqual(publish.status_code, 200, publish.text[:500])
        layout = publish.json()
        self.assertGreaterEqual(sum(t['row_count'] * t['column_count'] for t in layout['tables']), 4000)
        source, body, result = rate_publication(layout, self.product_id, self.document_id)
        repository = NumericTableArtifactRepository(DocumentService(self.database, self.database, self.writer))
        artifact_id = asyncio.run(repository.save(source, body, result))

        # Fresh client pool for each cold read. Subsequent requests reuse the pool.
        for name, path, count in (('saved', self.saved, 6), ('instant', self.instant, 3), ('trial', self.premium, 6)):
            self.storage.client = MinioStorage(*self.storage_args).client
            with (patch.object(self.storage.client, 'stat_object', wraps=self.storage.client.stat_object) as heads,
                  patch.object(self.storage.client, 'get_object', wraps=self.storage.client.get_object) as gets,
                  patch.object(numeric_artifacts, 'validate_numeric_publication',
                               wraps=numeric_artifacts.validate_numeric_publication) as validate):
                request = (lambda: self.client.post(path, headers=self.token, json=self.conditions)) if name == 'trial' else (
                    lambda: self.client.get(path, headers=self.token))
                responses, timing = self.timing(request, count)
                print(f'{name} cold/warm median ms={timing} HEAD/GET={heads.call_count}/{gets.call_count}, validations={validate.call_count}', flush=True)
                for response in responses:
                    self.assertEqual(response.status_code, 200, response.text[:500])
                    if name == 'trial':
                        self.assertEqual(Decimal(response.json()['annual_premium']), Decimal('125'))
                    elif name == 'saved':
                        self.assertEqual(response.content, publish.content)
                    else:
                        self.assertEqual(response.json(), layout)
                if name == 'saved':
                    saved_operations = heads.call_count, gets.call_count
                elif name == 'trial':
                    trial_operations = heads.call_count, gets.call_count
                    trial_validations = validate.call_count
        with self.subTest('saved requests'):
            self.assertEqual(saved_operations, (0, 6))
        with self.subTest('trial requests'):
            self.assertEqual(trial_operations, (0, 12))
        with self.subTest('trial validations'):
            self.assertEqual(trial_validations, 1)

        def quote():
            response = self.client.post(self.premium, headers=self.token, json=self.conditions)
            self.assertEqual(response.status_code, 200, response.text[:500])
            return response.json()

        self.assertEqual(self.client.post(self.premium, json=self.conditions).status_code, 401)
        layout_key = f'numeric-table-layouts/v1/{self.document_id}/{self.source_hash}/{source["layout_sha256"]}.json'
        payload = canonical_json(result)
        payload_key = repository._key(self.document_id, self.source_hash, digest(payload))
        for key, original in ((layout_key, body), (payload_key, payload)):
            with self.subTest(corrupted=key):
                asyncio.run(self.writer.put(key, b'!' + original[1:], 'application/json'))
                self.assertEqual(quote()['issue'], 'rate_unavailable')
                asyncio.run(self.writer.put(key, original, 'application/json'))
                self.assertEqual(Decimal(quote()['annual_premium']), Decimal('125'))

        self.sql('UPDATE numeric_table_artifact SET observation_count=0 WHERE id=%s', (artifact_id,))
        self.assertEqual(quote()['issue'], 'rate_unavailable')
        self.sql('UPDATE numeric_table_artifact SET observation_count=%s WHERE id=%s',
                 (len(result['observations']), artifact_id))
        self.sql('UPDATE document SET sha256=%s WHERE id=%s', ('0' * 64, self.document_id))
        self.assertEqual(quote()['issue'], 'rate_unavailable')
        self.assertEqual(self.client.get(self.saved, headers=self.token).status_code, 404)
        self.sql("UPDATE document SET sha256=%s, link_status='historical' WHERE id=%s",
                 (self.source_hash, self.document_id))
        self.assertEqual(quote()['issue'], 'rate_unavailable')
        self.assertIsNotNone(asyncio.run(repository.read(self.product_id, artifact_id)))
        self.assertEqual(self.client.get(self.saved, headers=self.token).content, publish.content)
        self.assertEqual(self.client.get(f'/api/products/{self.product_id}/parsed-layouts',
                                         headers=self.token).json(), {'items': []})
        self.sql("UPDATE document SET link_status='current' WHERE id=%s", (self.document_id,))
        self.assertEqual(Decimal(quote()['annual_premium']), Decimal('125'))
