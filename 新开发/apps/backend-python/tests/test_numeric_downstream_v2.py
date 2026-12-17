"""Native numeric consumption without original/layout rereads or v1 fallback."""

import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from baoxian_api.agent_runtime.numeric_table_model import iter_observations, observation_count
from baoxian_api.numeric_artifacts import NumericTableArtifactRepository
from baoxian_api.numeric_contract import canonical_json, digest
from baoxian_api.formula_inputs import FormulaInputService
from baoxian_api.numeric_pdf.common import stable_hash
from test_numeric_v2 import native
from numeric_fixtures import rate_result
from test_numeric_contract import publication


def native_snapshot():
    source, _, cash = publication('120', '120')
    coords = dict(age=34, sex='female', payment_years=3)
    cash['segments'][0]['conditions'].update(coords, timing='year_end')
    cash_artifact = dict(artifact_id=42, source={**source, 'payload_sha256': digest(canonical_json(cash))}, result=cash)
    rate = dict(artifact_id=43, source=dict(product_id=1), result=rate_result([(coords, '2')]))
    return coords, dict(formulas=[], rates=[rate], cash_values=[cash_artifact])


class NumericDownstreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_amount_only_read_never_fetches_input_layout(self):
        source, layout, result, _ = native()
        payload = canonical_json(result)
        entry = dict(source, id=42, layout_key='registered-layout', payload_sha256=digest(payload),
                     observation_count=1, unresolved_count=0)
        documents = SimpleNamespace(product=object(), _query=lambda *args: [entry])
        repository = NumericTableArtifactRepository(documents)

        async def read_object(documents, key, expected, kind):
            self.assertEqual(kind, 'numeric_table', 'amount consumer must not read layout')
            self.assertEqual(expected, digest(payload))
            return payload

        with patch('baoxian_api.numeric_artifacts._read_verified_object', side_effect=read_object) as read:
            record = await repository.read(1, 42)
        self.assertEqual(read.call_count, 1)
        self.assertNotIn('layout', record)
        self.assertEqual(record['source']['layout_sha256'], source['layout_sha256'])
        self.assertEqual(next(iter_observations(record['result']))['value'], '0')

    async def test_layout_consumer_reads_each_requested_object_once(self):
        source, layout, result, _ = native()
        payload = canonical_json(result)
        entry = dict(source, id=42, layout_key='registered-layout', payload_sha256=digest(payload),
                     observation_count=1, unresolved_count=0)
        documents = SimpleNamespace(product=object(), _query=lambda *args: [entry])
        repository = NumericTableArtifactRepository(documents)
        with patch('baoxian_api.numeric_artifacts._read_verified_object', new_callable=AsyncMock,
                   side_effect=lambda docs, key, expected, kind: layout if kind == 'numeric_input_layout' else payload) as read:
            record = await repository.read(1, 42, include_layout=True)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(record['layout']['document_version_id'], result['document_version_id'])

    async def test_registered_object_digest_and_version_guards_use_real_reader(self):
        from baoxian_api.association_layouts import AttachmentError
        from baoxian_api.documents import DocumentService
        from test_saved_layouts import MemoryStorage
        source, layout, result, _ = native()
        storage = MemoryStorage()
        documents = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', storage)
        payload = canonical_json(result)
        entry = dict(source, id=42, layout_key='registered-layout', payload_sha256=digest(payload),
                     observation_count=1, unresolved_count=0)
        repository = NumericTableArtifactRepository(documents)
        key = repository._key(1, source['source_sha256'], entry['payload_sha256'])
        storage.objects.update({key: payload, 'registered-layout': layout})
        with patch.object(documents, '_query', return_value=[entry]):
            record = await repository.read(1, 42)
            self.assertEqual(record['result'], result)
            self.assertEqual(storage.reads, [key])
            storage.objects[key] = payload + b' '
            with self.assertRaisesRegex(AttachmentError, 'numeric_table_hash_mismatch'):
                await repository.read(1, 42)
            storage.objects[key] = payload
            entry['layout_revision_id'] = 'f' * 64
            with self.assertRaisesRegex(ValueError, 'numeric_snapshot_mismatch'):
                await repository.read(1, 42)
            self.assertNotIn('registered-layout', storage.reads)

    async def test_business_reader_reuses_formula_numeric_dependency_for_amount_lookup(self):
        from baoxian_api.documents import DocumentService
        from baoxian_api.codex_release import staging_reader as prepare_reader
        from test_saved_layouts import MemoryStorage
        source, _, result, _ = native()
        payload = canonical_json(result)
        entry = dict(source, id=42, layout_key='registered-layout', payload_sha256=digest(payload),
                     observation_count=1, unresolved_count=0, current_document_type='cash_value_table')
        ref = dict(source, payload_sha256=entry['payload_sha256'], artifact_id=42, segment='s')
        storage = MemoryStorage()
        key = NumericTableArtifactRepository._key(1, source['source_sha256'], entry['payload_sha256'])
        storage.objects[key] = payload
        documents = DocumentService('mysql://localhost/unused', 'mysql://localhost/unused', storage)
        with (patch.object(documents, '_query', side_effect=lambda _, sql, args: [{'id': 42}]
                           if 'SELECT a.id ' in sql else [entry]),
              patch('baoxian_api.product_formulas.MySQLProductFormulaRepository.list_by_product',
                    return_value=[dict(evidence=[], definition={'numeric_artifacts': [ref]})])):
            snapshot = await prepare_reader(documents, 'mysql://localhost/unused')(1)
        self.assertEqual(len(snapshot['cash_values']), 1)
        self.assertEqual(storage.reads, [key])

    def test_non_native_payload_cannot_enter_cell_or_count_paths(self):
        result = dict(schema='retired-flat-format', observations=[])
        for read in (lambda: list(iter_observations(result)), lambda: observation_count(result)):
            with self.assertRaisesRegex(ValueError, 'numeric_table_v2_required'):
                read()

    def test_condition_filter_and_page_do_not_expand_other_cells(self):
        result = rate_result([(dict(age=age, sex='male', payment_years=3), str(age)) for age in range(100)])
        with patch('baoxian_api.agent_runtime.numeric_table_model.cell_source', wraps=(
                __import__('baoxian_api.agent_runtime.numeric_table_model', fromlist=['cell_source']).cell_source)) as locate:
            page = list(iter_observations(result, conditions={'age': 41}, offset=0, limit=1))
        self.assertEqual([row['value'] for row in page], ['41'])
        self.assertEqual(locate.call_count, 1)
        self.assertEqual([row['value'] for row in iter_observations(result, offset=2, limit=2)], ['2', '3'])

    async def test_formula_inputs_reuse_registration_without_original_or_saved_layout_reads(self):
        source, body, result, _ = native()
        import json
        layout = json.loads(body)
        version = stable_hash(['document-version-v1', '1', source['source_sha256']])
        layout['document_version_id'] = result['document_version_id'] = version
        row = dict(id=1, type='cash_value_table', sha256=source['source_sha256'], storage_key='original.pdf')
        documents = SimpleNamespace(_current_layout_documents=AsyncMock(return_value=[row]))
        inputs = FormulaInputService(documents)
        artifact = dict(artifact_id=42, source={**source, 'layout_key': 'registered-layout',
                                              'payload_sha256': digest(canonical_json(result))},
                        result=result, layout=layout)
        numeric = SimpleNamespace(read=AsyncMock(return_value=artifact))
        index = dict(product_id=1, index_record_id=3, company_id=7, company_name='Controlled company',
                     name='Controlled product', filing_number='2026', source_url='fixture')
        with (patch.object(inputs, '_index', new_callable=AsyncMock, return_value=index),
              patch.object(inputs, '_prepare_document', new_callable=AsyncMock,
                           side_effect=AssertionError('registered numeric must not reread original'))):
            prepared = await inputs.prepare('record', numeric_repository=numeric, numeric_artifact_ids=[42, 42])
        self.assertEqual(numeric.read.call_count, 1)
        self.assertEqual(prepared['documents'][0]['layout_key'], 'registered-layout')
        self.assertEqual(prepared['documents'][0]['original_verification'], 'numeric_registration')
        self.assertEqual(prepared['published_numeric'][42], artifact)

    def test_registered_numeric_cannot_be_renormalized_by_formula_task(self):
        from baoxian_api.agent_runtime.formula_extraction import _FormulaTask
        source, _, result, _ = native()
        document = dict(document_id=1, type='cash_value_table', layout=None)
        task = _FormulaTask(dict(product_id=1, documents=[document],
                                 published_numeric={42: dict(source=source, result=result)}), None, None, 'reuse')
        with self.assertRaisesRegex(ValueError, 'use_published_numeric_table'):
            task.normalize_formula_table(1, [])

    def test_fit_filter_does_not_hide_a_source_with_unknown_fixed_conditions(self):
        from baoxian_api.agent_runtime.formula_extraction import _FormulaTask
        source, _, result, _ = native()
        result['unresolved'] = [dict(table_id='table', rows=[0, 1], columns=[0, 1],
                                     reason='sex unknown', unknown_conditions=['sex'], candidates=[], evidence=[])]
        result['status'] = 'partial'
        result['segments'][0]['regions'][0]['cells'][0][0] = ['unresolved', '0', None]
        source = dict(source, payload_sha256=digest(canonical_json(result)))
        task = _FormulaTask(dict(product_id=1, documents=[dict(document_id=1, type='cash_value_table', layout=None)],
                                 published_numeric={42: dict(source=source, result=result)}), None, None, 'unknown')
        page = task.read_published_numeric_table(42, 's')
        with self.assertRaisesRegex(ValueError, 'unresolved_source_point'):
            task.validate_cash_value_fit(page['normalization_id'], 's', 'age',
                                         {'sex': 'female', 'payment_years': 0, 'policy_year': 0}, [34], '0.5')

    def test_native_cash_and_bidirectional_rate_through_http(self):
        from fastapi.testclient import TestClient
        from baoxian_api.app import create_app
        coords, snapshot = native_snapshot()
        app = create_app(internal_api_token='controlled', illustration_reader=AsyncMock(return_value=snapshot))
        with TestClient(app, headers={'Authorization': 'Bearer controlled'}) as client:
            forward = client.post('/api/products/1/illustration/premium', json=dict(coords, basic_amount='10000'))
            self.assertEqual(forward.json()['annual_premium'], '2000')
            reverse = client.post('/api/products/1/illustration/premium', json=dict(coords, annual_premium='2000'))
            self.assertEqual(reverse.json()['basic_amount'], '10000')
            request = dict(coords, basic_amount='10000', years=[0], metrics=['cash_value'])
            response = client.post('/api/products/1/illustration/years', json=request)
            self.assertEqual(response.status_code, 200, response.text)
            output = response.json()
            self.assertEqual(output['rows'], [{'year': 0, 'cash_value': '1200.0'}])
            original = output['calculation']['cash_value']['values_per_unit'][0]['original_cell']
            self.assertEqual((original['artifact_id'], original['page'], original['row'], original['column']), (42, 1, 0, 0))
            event = client.post('/api/products/1/illustration/years', json=dict(
                request, scenario='surrender', exit_timing='event_day')).json()
            self.assertIsNone(event['exit']['amount'])

    async def test_native_numeric_mcp_tools_match_authenticated_http(self):
        import httpx
        from baoxian_api.app import create_app
        from baoxian_api.insurance_mcp import build_server
        coords, snapshot = native_snapshot()
        app = create_app(internal_api_token='controlled', illustration_reader=AsyncMock(return_value=snapshot))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test',
                                     headers={'Authorization': 'Bearer controlled'}) as api:
            server = build_server(api)
            request = dict(coords, basic_amount='10000', years=[0], metrics=['cash_value'])
            http = await api.post('/api/products/1/illustration/years', json=request)
            result = await server.call_tool('query_insurance_years', dict(product_id=1, query=request))
            self.assertFalse(result.isError, result)
            self.assertEqual(result.structuredContent, http.json())
            self.assertEqual(result.structuredContent['rows'], [{'year': 0, 'cash_value': '1200.0'}])
            result = await server.call_tool('calculate_insurance_premium', dict(
                product_id=1, conditions=dict(coords, basic_amount='10000')))
            self.assertFalse(result.isError, result)
            self.assertEqual(result.structuredContent['annual_premium'], '2000')

    def test_single_premium_uses_canonical_zero_axis_and_one_actual_payment(self):
        from fastapi.testclient import TestClient
        from baoxian_api.app import create_app
        coords, snapshot = native_snapshot()
        native_coords = dict(coords, payment_years=0, payment_mode='single', coverage_years=10)
        snapshot['rates'][0]['result'] = rate_result([(native_coords, '200')], measure=dict(
            unit='CNY', denominator='sum_assured', quantity='single_premium', basis=1000))
        snapshot['cash_values'][0]['result']['segments'][0]['conditions'].update(native_coords)
        app = create_app(internal_api_token='controlled', illustration_reader=AsyncMock(return_value=snapshot))
        request = dict(age=34, sex='female', payment_mode='single', coverage_years=10, basic_amount='10000')
        with TestClient(app, headers={'Authorization': 'Bearer controlled'}) as client:
            premium = client.post('/api/products/1/illustration/premium', json=request).json()
            self.assertEqual((premium['single_premium'], premium['total_premium']), ('2000', '2000'))
            cash = client.post('/api/products/1/illustration/years', json=dict(
                request, years=[0], metrics=['cash_value'])).json()
            self.assertEqual(cash['rows'], [{'year': 0, 'cash_value': '1200.0'}])

    def test_received_file_queries_pinned_values_without_layout_or_pdf(self):
        from baoxian_api.numeric_artifact_workflow import read_received_numeric, numeric_page
        source, _, result, _ = native()
        body = canonical_json(result)
        receipt = dict(source, payload_sha256=digest(body))
        record = read_received_numeric(receipt, body)
        page = numeric_page(record, 's', conditions={'age': 34}, offset=0, limit=1)
        self.assertEqual(page['observations'][0]['value'], '0')
        self.assertEqual(page['source'], receipt)
        for mismatch in (dict(receipt, payload_sha256='c' * 64),
                         dict(receipt, layout_revision_id='d' * 64),
                         dict(receipt, source_sha256='e' * 64)):
            with self.assertRaisesRegex(ValueError, 'numeric_.*mismatch'):
                read_received_numeric(mismatch, body)

    def test_raw_cash_component_does_not_implicitly_become_full_surrender(self):
        from baoxian_api.illustration import Conditions, illustration
        coords, snapshot = native_snapshot()
        conditions = Conditions(**coords, basic_amount='10000', scenario='surrender', exit_year=0)
        result = illustration(1, snapshot, conditions, years=[0])
        self.assertIsNone(result['exit']['amount'])
        snapshot['cash_values'][0]['result']['segments'][0]['conditions']['cash_component'] = 'total'
        result = illustration(1, snapshot, conditions, years=[0])
        self.assertEqual(result['exit']['amount'], '1200')


if __name__ == '__main__':
    unittest.main()
