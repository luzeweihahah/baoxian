import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from pymysql.err import DataError

from baoxian_api.companies import MySQLCompanyService
from baoxian_api.product_formulas import FormulaSourceError, MySQLProductFormulaRepository
from test_company_api import test_database_url


class ProductFormulaTests(unittest.TestCase):
    def setUp(self):
        url = test_database_url()
        self.database = MySQLCompanyService(url)
        self.repository = MySQLProductFormulaRepository(url)
        self.products = []
        self.addCleanup(self._clean)
        with self.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute('INSERT INTO company (name) VALUES (%s)', ('formula-' + uuid4().hex,))
            self.company = cursor.lastrowid
            for _ in range(2):
                cursor.execute("""
                    INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,
                                         source_url,category_code,category_name)
                    VALUES (%s,'同名产品','同名产品','active',UTC_TIMESTAMP(),'fixture','life','寿险')
                    """, (self.company,))
                self.products.append(cursor.lastrowid)
        self.product, self.peer = self.products
        self.document = self._document(self.product, 'a')
        self.other = self._document(self.peer, 'b')

    def _clean(self):
        with self.database._connect() as connection, connection.cursor() as cursor:
            if self.products:
                for table in ('product_formula', 'document', 'product'):
                    key = 'id' if table == 'product' else 'product_id'
                    cursor.execute(f'DELETE FROM {table} WHERE {key} IN %s', (tuple(self.products),))
            cursor.execute('DELETE FROM company WHERE id=%s', (self.company,))

    def _document(self, product_id, digit, kind='clause'):
        with self.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO document (product_id,type,sha256,mime_type,size,storage_key)
                VALUES (%s,%s,%s,'application/pdf',1,'fixture')
                """, (product_id, kind, digit * 64))
            return cursor.lastrowid

    def _scope(self, document_id=None, digit='a', *, pages=None, complete=True):
        document_id = self.document if document_id is None else document_id
        return {document_id: {
            'source_sha256': digit * 64, 'layout_version': 'document-content-v1',
            'layout_sha256': 'c' * 64, 'pages': pages, 'complete': complete,
        }}

    def _evidence(self, document_id, digit='a', *, role='primary', page=1):
        return {
            'document_id': document_id, 'source_sha256': digit * 64,
            'layout_version': 'document-content-v1', 'layout_sha256': 'c' * 64,
            'page': page, 'reference': {'block_id': 'b1'}, 'quote': '保险金为基本保额',
            'role': role,
        }

    def _formula(self, document_id=None, digit='a', *, start=2, page=1, title='保险金',
                 topic='身故给付'):
        document_id = self.document if document_id is None else document_id
        return {
            'document_id': document_id, 'topic': topic, 'title': title,
            'source_text': '保险金为基本保额',
            'source_position': {'page': page, 'location': {'start': start, 'end': start + 8},
                                'result_location': {'start': start, 'end': start + 3}},
            'definition': {'version': 1, 'result': '保险金', 'expression': '基本保额'},
            'evidence': [self._evidence(document_id, digit, page=page)],
            'review_status': 'supported',
        }

    def test_same_source_is_idempotent_even_if_topic_and_layout_reference_change(self):
        original = self._formula()
        self.repository.save(self.product, self._scope(), [original])
        first, = self.repository.list_by_product(self.product)
        self.repository.save(self.product, self._scope(), [original, original])
        self.assertEqual(self.repository.list_by_product(self.product), [first])

        renamed = self._formula(topic='航空意外额外给付')
        renamed['evidence'][0]['reference'] = {'block_id': 'b2'}
        self.repository.save(self.product, self._scope(), [renamed])
        row, = self.repository.list_by_product(self.product, topic='航空意外额外给付')
        self.assertEqual((row['id'], row['created_at']), (first['id'], first['created_at']))
        self.assertEqual((row['definition'], row['evidence']), (renamed['definition'], renamed['evidence']))
        self.assertEqual(self.repository.list_by_product(self.peer), [])

    def test_partial_preserves_complete_rows_and_full_reconciles_only_same_scope(self):
        first, second = self._formula(), self._formula(start=25, page=2)
        self.repository.save(self.product, self._scope(pages=[1, 2]), [first, second])

        partial = self._formula(title='部分识读')
        partial['review_status'] = 'needs_review'
        self.repository.save(self.product, self._scope(pages=[1, 2], complete=False), [partial])
        self.repository.save(self.product, self._scope(pages=[1], complete=False), [])
        self.assertEqual({r['title'] for r in self.repository.list_by_product(self.product)}, {'保险金'})
        self.assertEqual(len(self.repository.list_by_product(self.product)), 2)

        self.repository.save(self.product, self._scope(pages=[1]), [])
        self.assertEqual(len(self.repository.list_by_product(self.product)), 2)
        self.repository.save(self.product, self._scope(pages=[2, 1]), [first])
        self.assertEqual(len(self.repository.list_by_product(self.product)), 1)

    def test_cross_product_and_incompatible_evidence_reject_the_whole_submission(self):
        good = self._formula()
        bad = self._formula(start=25)
        bad['evidence'].append(self._evidence(self.other, 'b', role='supporting'))
        with self.assertRaises(FormulaSourceError):
            self.repository.save(self.product, self._scope() | self._scope(self.other, 'b'), [good, bad])
        self.assertEqual(self.repository.list_by_product(self.product), [])
        bad['evidence'][-1] = dict(self._evidence(self.document, role='supporting'), layout_sha256='d' * 64)
        with self.assertRaises(FormulaSourceError):
            self.repository.save(self.product, self._scope(), [good, bad])
        self.assertEqual(self.repository.list_by_product(self.product), [])

    def test_database_write_failure_rolls_back_the_entire_batch(self):
        oversized = self._formula(start=25)
        oversized['source_text'] = '原文' * 12000
        with self.assertRaises(DataError):
            self.repository.save(self.product, self._scope(), [self._formula(), oversized])
        self.assertEqual(self.repository.list_by_product(self.product), [])

    def test_invalid_original_hash_cannot_replace_saved_rows(self):
        self.repository.save(self.product, self._scope(), [self._formula()])
        first, = self.repository.list_by_product(self.product)
        with self.assertRaises(FormulaSourceError):
            self.repository.save(self.product, self._scope(digit='b'), [])
        self.assertEqual(self.repository.list_by_product(self.product), [first])

    def test_version_switch_filters_history_and_rejects_a_waiting_stale_writer(self):
        self.repository.save(self.product, self._scope(), [self._formula()])
        replacement = self._document(self.product, 'b')
        with self.database._connect() as connection, connection.cursor() as cursor, ThreadPoolExecutor() as pool:
            connection.begin()
            cursor.execute('SELECT id FROM product WHERE id=%s FOR UPDATE', (self.product,))
            cursor.execute("UPDATE document SET link_status='historical' WHERE id=%s", (self.document,))
            started = Event()

            def old_submission():
                started.set()
                return self.repository.save(self.product, self._scope(), [])

            pending = pool.submit(old_submission)
            try:
                self.assertTrue(started.wait(timeout=5))
            finally:
                connection.commit()
            with self.assertRaises(FormulaSourceError):
                pending.result(timeout=5)

        self.repository.save(self.product, self._scope(replacement, 'b'), [self._formula(replacement, 'b')])
        current, = self.repository.list_by_product(self.product)
        historical, = self.repository.list_by_product(self.product, document_id=self.document)
        self.assertEqual((current['document_id'], historical['document_id']), (replacement, self.document))

    def test_concurrent_replays_leave_one_formula(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(self.repository.save, self.product, self._scope(), [self._formula()])
                       for _ in range(4)]
            for result in pending:
                result.result(timeout=5)
        self.assertEqual(len(self.repository.list_by_product(self.product)), 1)

    def test_supporting_document_version_change_removes_current_formula(self):
        supporting = self._document(self.product, 'b', kind='rate_table')
        formula = self._formula()
        formula['evidence'].append(self._evidence(supporting, 'b', role='supporting'))
        scope = self._scope() | self._scope(supporting, 'b', complete=False)
        self.repository.save(self.product, scope, [formula])
        self.assertEqual(len(self.repository.list_by_product(self.product)), 1)
        with self.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute("UPDATE document SET link_status='historical' WHERE id=%s", (supporting,))
        self.assertEqual(self.repository.list_by_product(self.product), [])
        historical, = self.repository.list_by_product(self.product, document_id=self.document)
        self.assertEqual(historical['evidence'], formula['evidence'])
