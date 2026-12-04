import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.illustration import Conditions, RateConditions
from baoxian_api.illustration_tools import YearsInput, calculate_premium, full_illustration, query_years
from baoxian_api.insurance_conversation import ConversationService, ConversationTools, TurnStream
from baoxian_api.insurance_service import InsuranceService
from baoxian_api.products import ProductNotFoundError
from test_illustration import KEY, RULE, TABLE


def lookup(definition, *, table_key, age, year):
    return dict(value='612.76', quality='external_fit', unit=TABLE['unit'],
                absolute_tolerance='2.0', relative_tolerance='0.005')


class Products:
    def list(self, *, q, limit):
        return [dict(id=id, name='同名产品', companyName='示例公司', filingNumber=str(id))
                for id in (382, 383) if q in '同名产品'][:limit]

    def get(self, product_id):
        try:
            return next(row for row in self.list(q='', limit=2) if row['id'] == product_id)
        except StopIteration:
            raise ProductNotFoundError(product_id) from None


async def read(product_id):
    definition = dict(RULE['definition'], tables={KEY: dict(TABLE, sex='男')})
    return [dict(RULE, product_id=product_id, document_id=product_id + 1, definition=definition)]


RATE = dict(
    artifact_id=9, source=dict(product_id=382),
    result=dict(document_type='premium_rate', observations=[dict(
        conditions=dict(age=0, sex='male', payment_years=1), status='value', value='2500', source={},
        measure=dict(quantity='sum_assured', denominator='annual_premium', basis=1000, unit='CNY'),
    )]),
)


class ControlledRunner:
    def __init__(self):
        self.calls = []
        self.transcripts = {}
        self.started = Event()
        self.finish = Event()

    def new_id(self):
        return 'hermes-fixture-' + uuid4().hex

    def list_ids(self):
        return list(reversed(self.transcripts))

    def history(self, session_id, checkpoint):
        return {key: value for key, value in self.transcripts[session_id].items() if key <= checkpoint}

    def complete(self, session_id, checkpoint, message, answer):
        self.transcripts.setdefault(session_id, {})[checkpoint + 1] = dict(message=message, answer=answer)
        return dict(status='completed', answer=answer, checkpoint=checkpoint + 1)

    def __call__(self, message, instructions, conversation_id, turn_id, checkpoint, tools, *, stream=None):
        self.calls.append(conversation_id)
        if stream is not None:
            stream.delta('原生文本片段')
        handlers = {tool['schema']['name']: tool['handler'] for tool in tools}
        if message == 'timeout':
            handlers['select_insurance_product']({'product_id': 383})
            raise TimeoutError('private provider error')
        if message == 'block':
            self.started.set()
            if not self.finish.wait(5):
                raise TimeoutError
        if message == '找同名产品':
            candidates = handlers['search_insurance_products']({'query': '同名产品'})
            return self.complete(conversation_id, checkpoint, message, str([item['product_id'] for item in candidates]))
        if message != '依据':
            conditions = dict(annual_premium='3000')
            if message == '试算':
                conditions = dict(sex='male', payment_years=1, table_key=KEY, age=0,
                                  annual_premium='2000', scenario='surrender', exit_year=0)
            elif message == '改成1岁':
                conditions = dict(age=1)
            receipt = handlers['query_insurance_years']({**conditions, 'years': [0], 'metrics': ['cash_value'],
                                                         'scenario': 'surrender'})
            answer = receipt['exit']['amount'] or '投保年龄待核'
        else:
            evidence = handlers['read_insurance_evidence']({})
            answer = str(evidence['formulas'][0]['document_id'])
        return self.complete(conversation_id, checkpoint, message, answer)


class InsuranceConversationTest(unittest.TestCase):
    def test_benefit_tools_use_reviewed_binding_without_changing_quote_conditions(self):
        from unittest.mock import patch
        from test_benefits import DEATH_FACTS, DEATH_GROUP, PRODUCT, death_fixture

        rows, registry = death_fixture()
        conditions = {'age': 30}
        tools = ConversationTools(Products(), lambda _: rows, lookup, PRODUCT, conditions)
        handlers = {item['schema']['name']: item['handler'] for item in tools.definitions()}
        with patch('baoxian_api.benefits._registry', return_value=registry):
            schema = handlers['get_insurance_benefit_requirements']({})
            self.assertEqual(schema['default_mode'], 'normal')
            result = handlers['calculate_insurance_benefits'](dict(group_keys=[DEATH_GROUP], facts=DEATH_FACTS))
        settlement = result['groups'][0]['settlement']
        self.assertEqual(settlement['status'], 'calculated')
        self.assertEqual(settlement['branch_id'], 'covered_death')
        self.assertTrue(settlement['used_assumptions'])
        self.assertEqual(tools.receipt()['benefit_result'], result)
        self.assertEqual(tools.receipt()['conditions'], conditions)
        self.assertIsNone(tools.receipt()['result'])
        tools.select(383)
        self.assertIsNone(tools.receipt().get('benefit_result'))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.runner = ControlledRunner()
        self.client = self.reopen()

    def reopen(self):
        app = create_app(internal_api_token='test', product_service=Products(),
                         illustration_reader=read, illustration_lookup=lookup,
                         conversation_service=ConversationService(self.path, self.runner, self.runner))
        return TestClient(app, headers={'Authorization': 'Bearer test'})

    def send(self, request_id, message, conversation_id=None, product_id=None, code=200, client=None):
        response = (client or self.client).post('/api/insurance/chat', json=dict(
            request_id=request_id, message=message, conversation_id=conversation_id, product_id=product_id,
        ))
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def test_focused_queries_only_compute_requested_years_and_full_table_is_explicit(self):
        value_lookup = Mock(wraps=lookup)
        tools = ConversationTools(Products(), lambda product_id: asyncio.run(read(product_id)), value_lookup, None, {})
        tools._search({'query': '同名'})
        tools.select(382)
        self.assertEqual(tools.receipt()['candidates'], [])
        handlers = {item['schema']['name']: item['handler'] for item in tools.definitions()}
        quote, years, full = (handlers[name] for name in (
            'calculate_insurance_premium', 'query_insurance_years', 'insurance_illustration'))
        base = dict(age=0, sex='male', payment_years=1, annual_premium='2000')
        scalar = quote(base)
        self.assertEqual(scalar['annual_premium'], '2000')
        self.assertEqual(scalar['total_premium'], '2000')
        self.assertNotIn('rows', scalar)
        self.assertEqual(tools.receipt()['result']['rows'], [])
        value_lookup.assert_not_called()
        self.assertIn('error', years({'metrics': ['cash_value']}))
        self.assertIn('error', quote({'years': [0]}))
        result = years({'years': [0], 'metrics': ['cash_value']})
        self.assertEqual(result['rows'], [{'year': 0, 'cash_value': '1225.5'}])
        context = result['calculation']
        self.assertEqual(result['conditions']['annual_premium'], '2000')
        self.assertEqual(result['conditions']['payment_years'], 1)
        self.assertEqual(context['cash_value'], {
            'basis': {'input': 'annual_premium', 'amount': '2000', 'table_unit_amount': '1000'},
            'values_per_unit': [{'year': 0, 'amount': '612.76', 'quality': 'external_fit'}],
            'available_years': [[0, 1]],
            'timing': 'year_end',
            'table_type': '现金价值',
            'unit': TABLE['unit'],
            'formula_id': 12,
            'document_id': 383,
            'source_sha256': None,
        })
        self.assertNotIn('rate_conversion', context)
        self.assertEqual([call.kwargs['year'] for call in value_lookup.call_args_list], [0])
        stored = tools.receipt()
        self.assertEqual(stored['result']['rows'][0]['cash_value'], '1225.52')
        self.assertEqual(stored['result']['display'], 'focused')
        self.assertNotIn('years', stored['conditions'])
        outside = years({'years': [99], 'metrics': ['cash_value']})
        self.assertEqual(outside['rows'], [{'year': 99, 'cash_value': None}])
        subset = years({'years': [99, 0], 'metrics': ['cash_value']})
        self.assertEqual(subset['rows'], [{'year': 99, 'cash_value': None}, {'year': 0, 'cash_value': '1225.5'}])
        self.assertEqual(subset['status'], 'partial')
        self.assertEqual(len(tools.receipt()['result']['rows']), 1)
        self.assertIn('error', full({'years': [0]}))
        table = full({})
        self.assertEqual([row['policy_year'] for row in table['rows']], [1])
        self.assertEqual([row['source_year'] for row in tools.receipt()['result']['rows']], [0, 1])
        self.assertEqual(tools.receipt()['result']['display'], 'full')
        self.assertNotIn('source', table)
        lookup_count = value_lookup.call_count
        self.assertEqual(years({'years': [1], 'metrics': ['premium']})['rows'], [{'year': 1, 'premium': '2000'}])
        self.assertEqual(value_lookup.call_count, lookup_count)
        self.assertEqual(tools.receipt()['result']['display'], 'full')

    def test_focused_surrender_includes_rate_used_to_derive_premium(self):
        rates = [RATE]
        read_snapshot = Mock(side_effect=lambda product_id: dict(formulas=asyncio.run(read(product_id)), rates=rates))
        read_rates = Mock(return_value=dict(rates=rates))
        tools = ConversationTools(Products(), read_snapshot, lookup, None, {}, read_rates=read_rates)
        tools.select(382)
        handlers = {item['schema']['name']: item['handler'] for item in tools.definitions()}
        quote = handlers['calculate_insurance_premium'](dict(age=0, sex='male', payment_years=1, basic_amount='5000'))
        read_rates.assert_called_once_with(382)
        read_snapshot.assert_not_called()
        conversion = {
            'given': 'basic_amount', 'given_amount': '5000', 'derived': 'annual_premium', 'derived_amount': '2000',
            'rate': '2500', 'quantity': 'sum_assured', 'denominator': 'annual_premium', 'per_amount': '1000',
        }
        self.assertEqual(quote['rate_conversion'], conversion)
        args = dict(years=[0], metrics=['cash_value'], scenario='surrender')
        result = handlers['query_insurance_years'](args)
        self.assertEqual(result['exit']['amount'], '1225.5')
        self.assertEqual(result['calculation']['rate_conversion'], conversion)
        self.assertEqual(result['calculation']['cash_value']['basis']['amount'], '2000')
        precise_premium = '3000.123456789012345678901234'
        direct = handlers['query_insurance_years'](args | {'annual_premium': precise_premium})
        self.assertEqual(direct['calculation']['cash_value']['basis']['amount'], precise_premium)
        self.assertEqual(direct['exit']['amount'], '1838.4')
        self.assertNotIn('rate_conversion', direct['calculation'])

    def test_direct_search_and_evidence_do_not_require_a_selected_product(self):
        products = Products()
        rule, = asyncio.run(read(382))
        snapshot = {'formulas': [rule, {**rule, 'id': 13, 'product_id': 383},
                                 {**rule, 'id': 14, 'evidence_pages': [{'status': 'stale'}]}]}
        service = InsuranceService(products, Mock(return_value=snapshot))
        self.assertEqual([item['product_id'] for item in service.search_products('同名')], [382, 383])
        evidence = service.read_insurance_evidence(382)
        self.assertEqual([item['formula_id'] for item in evidence['formulas']], [12])
        self.assertEqual(evidence['formulas'][0]['document_id'], 383)
        self.assertEqual(service.read_insurance_evidence(382, 13)['formulas'], [])
        self.assertEqual([item['formula_id'] for item in service.read_insurance_evidence(383)['formulas']], [13])
        with self.assertRaises(ProductNotFoundError):
            service.read_insurance_evidence(384)

    def test_direct_calculations_match_product_http_and_conversation(self):
        async def snapshot(product_id):
            return dict(formulas=await read(product_id), rates=[RATE])

        def read_snapshot(product_id):
            return asyncio.run(snapshot(product_id))

        products = Products()
        service = InsuranceService(products, read_snapshot, lookup)
        app = create_app(internal_api_token='test', product_service=products, illustration_reader=snapshot,
                         illustration_lookup=lookup)
        tools = ConversationTools(products, read_snapshot, lookup, 382, {})
        handlers = {item['schema']['name']: item['handler'] for item in tools.definitions()}
        conditions = dict(age=0, sex='male', payment_years=1, basic_amount='5000')
        cases = (
            ('premium', 'calculate_insurance_premium', calculate_premium, RateConditions, {}),
            ('years', 'query_insurance_years', query_years, YearsInput, dict(years=[0], metrics=['cash_value'])),
            ('full', 'insurance_illustration', full_illustration, Conditions, {}),
        )
        with TestClient(app, headers={'Authorization': 'Bearer test'}) as client:
            for path, name, projection, model, extra in cases:
                with self.subTest(tool=name):
                    args = {**conditions, **extra}
                    result, output = service.calculate(382, projection, model(**args))
                    response = client.post(f'/api/products/382/illustration/{path}', json=args)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json(), output)
                    self.assertEqual(handlers[name](args), output)
                    self.assertEqual(tools.receipt()['result'], result)
                    if path == 'premium':
                        self.assertEqual(output['annual_premium'], '2000')
                        self.assertEqual(output['rate_conversion']['per_amount'], '1000')
                    else:
                        self.assertEqual(result['rows'][0]['cash_value'], '1225.52')
                        self.assertEqual(output['rows'][0]['cash_value'], '1225.5')
                        if path == 'years':
                            self.assertEqual(output['rows'], [{'year': 0, 'cash_value': '1225.5'}])
                        else:
                            self.assertEqual([row['policy_year'] for row in output['rows']], [1])

        _, missing = service.calculate(382, calculate_premium, RateConditions())
        self.assertEqual(missing['status'], 'needs_conditions')
        self.assertIsNone(missing['annual_premium'])

    def test_native_id_and_transcript_are_public_and_legacy_link_is_rejected(self):
        first = self.send('native', '试算', product_id=382)
        cid = first['conversation_id']
        self.assertTrue(cid.startswith('hermes-fixture-'))
        self.runner.transcripts[cid][1] = dict(message='Hermes 读回问题', answer='Hermes 读回答复')
        with closing(sqlite3.connect(self.path / 'conversations.sqlite3')) as db, db:
            request_hash, saved = db.execute('SELECT input, receipt FROM turns').fetchone()
            self.assertEqual(len(request_hash), 64)
            self.assertNotIn('answer', json.loads(saved))
            self.assertNotIn('message', json.loads(saved))
            legacy = uuid5(NAMESPACE_URL, 'baoxian:local:legacy').hex
            db.execute('INSERT INTO conversations SELECT ?, owner, updated_at, product_id, conditions, checkpoint '
                       'FROM conversations WHERE id=?', (legacy, cid))
            old = dict(first, conversation_id=legacy, request_id='legacy', answer='旧项目回执')
            db.execute('INSERT INTO turns VALUES(?,?,?,?,?)', (legacy, 'legacy', json.dumps(
                dict(message='试算', request_id='legacy', product_id=382), ensure_ascii=False,
                separators=(', ', ': ')), json.dumps(old), 'completed'))
        self.runner.transcripts['insurance-' + legacy] = self.runner.transcripts[cid].copy()
        self.assertEqual(self.client.get('/api/insurance/conversations/' + legacy).status_code, 404)
        self.send('legacy-next', '依据', legacy, code=404)
        found = self.client.get('/api/insurance/conversations/insurance-' + legacy).json()
        self.assertEqual(found['conversation_id'], 'insurance-' + legacy)
        self.assertEqual(found['turns'][0]['answer'], 'Hermes 读回答复')
        self.assertEqual(self.send('native', '试算', product_id=382)['message'], 'Hermes 读回问题')
        self.assertEqual(self.send('legacy', '试算', 'insurance-' + legacy, product_id=382)['answer'], 'Hermes 读回答复')

    def test_disconnect_interrupts_the_current_native_agent(self):
        async def scenario():
            stream = TurnStream(asyncio.get_running_loop())
            agent = Mock()
            finished = Event()

            def invoke(*, stream):
                agent.interrupt.side_effect = lambda **_: finished.set()
                self.assertTrue(stream.attach(agent))
                stream.delta('partial')
                if not finished.wait(3):
                    raise TimeoutError('disconnect did not stop the agent')
                stream.detach()
                return SimpleNamespace(body=b'{}', status_code=200)

            frames = stream.frames(invoke)
            self.assertIn('partial', await anext(frames))
            await frames.aclose()
            agent.interrupt.assert_called_once_with(hard_cancel=True)

        asyncio.run(scenario())

    def test_stream_returns_native_delta_and_durable_reply(self):
        response = self.client.post('/api/insurance/chat', headers={'Accept': 'text/event-stream'},
                                    json=dict(request_id='stream', message='试算', product_id=382))
        self.assertIn('text/event-stream', response.headers['content-type'])
        chunks = response.text.strip().split('\n\n')
        self.assertIn('原生文本片段', chunks[0])
        status = json.loads(chunks[-1].split('data: ', 1)[1])
        self.assertEqual(status['status'], 200)
        reply = status['body']
        self.assertEqual(reply['result']['exit']['amount'], '1225.52')
        listed = self.client.get('/api/insurance/conversations').json()['items']
        self.assertEqual([item['conversation_id'] for item in listed], [reply['conversation_id']])

    def test_search_select_two_turns_reopen_and_switch_sources(self):
        found = self.send('a', '找同名产品')
        conversation_id = found['conversation_id']
        self.assertEqual(found['answer'], '[382, 383]')
        self.assertEqual([row['product_id'] for row in found['candidates']], [382, 383])
        self.assertIsNone(found['product_id'])
        first = self.send('b', '试算', conversation_id, 382)
        direct = self.client.post('/api/products/382/illustration', json=first['conditions']).json()
        self.assertEqual({key: value for key, value in first['result'].items() if key != 'display'}, direct)
        self.assertEqual(first['result']['exit']['amount'], '1225.52')
        other = self.reopen()
        second = self.send('c', '改成3000', conversation_id, client=other)
        self.assertEqual(second['result']['exit']['amount'], '1838.28')
        self.assertEqual(self.send('d', '依据', conversation_id)['evidence'][0]['formulas'][0]['document_id'], 383)
        switched = self.send('e', '依据', conversation_id, 383)
        self.assertEqual(switched['evidence'][0]['formulas'][0]['document_id'], 384)
        self.assertIsNone(switched['conditions']['annual_premium'])
        history = other.get(f'/api/insurance/conversations/{conversation_id}').json()
        self.assertEqual([row['answer'] for row in history['turns']], ['[382, 383]', '1225.5', '1838.3', '383', '384'])
        fresh = self.send('f', '找同名产品')
        self.assertNotEqual(fresh['conversation_id'], conversation_id)
        self.assertEqual(len(other.get('/api/insurance/conversations').json()['items']), 2)

    def test_out_of_domain_and_unrecognized_product(self):
        first = self.send('a', '试算', product_id=382)
        unsupported = self.send('b', '改成1岁', first['conversation_id'])
        self.assertIsNone(unsupported['result']['exit']['amount'])
        self.assertIn('投保年龄超出现价模型已验证范围', unsupported['gaps'])
        self.assertEqual(self.send('unknown-product', '试算', product_id=99, code=404)['code'], 'not_found')

    def test_replay_busy_failure_and_auth(self):
        first = self.send('same', '试算', product_id=382)
        conversation_id = first['conversation_id']
        self.assertEqual(self.send('same', '试算', product_id=382, client=self.reopen()), first)
        self.assertEqual(self.send('same', '改成3000', product_id=382, code=409)['code'], 'request_conflict')
        failed = self.send('timeout', 'timeout', conversation_id, code=503)
        self.assertEqual((failed['status'], failed['product_id']), ('failed', 382))
        self.assertNotIn('private', str(failed))
        self.assertEqual(self.send('timeout', 'timeout', conversation_id, code=503), failed)
        results = []
        worker = Thread(target=lambda: results.append(self.send('running', 'block', conversation_id)))
        worker.start()
        try:
            self.assertTrue(self.runner.started.wait(4))
            self.assertEqual(self.send('running', 'block', conversation_id, code=202)['status'], 'running')
            self.assertEqual(self.send('other', '改成3000', conversation_id, code=409)['code'], 'conversation_busy')
        finally:
            self.runner.finish.set()
            worker.join()
        self.assertEqual(results[0]['status'], 'completed')
        self.assertEqual(len(self.runner.calls), 3)
        self.assertEqual(self.client.get('/api/insurance/conversations', headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        self.assertEqual(self.send('unknown', '找同名产品', 'unknown', code=404)['code'], 'conversation_not_found')
