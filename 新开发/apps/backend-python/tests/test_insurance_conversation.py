import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.insurance_conversation import ConversationService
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


class ControlledRunner:
    def __init__(self):
        self.calls = []
        self.started = Event()
        self.finish = Event()

    def __call__(self, message, instructions, conversation_id, turn_id, checkpoint, tools):
        self.calls.append(conversation_id)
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
            return dict(status='completed', answer=str([item['product_id'] for item in candidates]), checkpoint=1)
        if message != '依据':
            conditions = dict(annual_premium='3000')
            if message == '试算':
                conditions = dict(sex='male', payment_years=1, table_key=KEY, age=0,
                                  annual_premium='2000', scenario='surrender', exit_year=0)
            elif message == '改成1岁':
                conditions = dict(age=1)
            receipt = handlers['illustrate_product'](conditions)
            answer = receipt['exit']['amount'] or '投保年龄待核'
        else:
            evidence = handlers['read_insurance_evidence']({})
            answer = str(evidence['formulas'][0]['document_id'])
        return dict(status='completed', answer=answer, checkpoint=checkpoint + 1)


class InsuranceConversationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.runner = ControlledRunner()
        self.client = self.reopen()

    def reopen(self):
        app = create_app(internal_api_token='test', product_service=Products(),
                         illustration_reader=read, illustration_lookup=lookup,
                         conversation_service=ConversationService(self.path, self.runner))
        return TestClient(app, headers={'Authorization': 'Bearer test'})

    def send(self, request_id, message, conversation_id=None, product_id=None, code=200, client=None):
        response = (client or self.client).post('/api/insurance/chat', json=dict(
            request_id=request_id, message=message, conversation_id=conversation_id, product_id=product_id,
        ))
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def test_search_select_two_turns_reopen_and_switch_sources(self):
        found = self.send('a', '找同名产品')
        conversation_id = found['conversation_id']
        self.assertEqual(found['answer'], '[382, 383]')
        self.assertEqual([row['product_id'] for row in found['candidates']], [382, 383])
        self.assertIsNone(found['product_id'])
        first = self.send('b', '试算', conversation_id, 382)
        direct = self.client.post('/api/products/382/illustration', json=first['conditions']).json()
        self.assertEqual(first['result'], direct)
        self.assertEqual(first['result']['exit']['amount'], '1225.52')
        other = self.reopen()
        second = self.send('c', '改成3000', conversation_id, client=other)
        self.assertEqual(second['result']['exit']['amount'], '1838.28')
        self.assertEqual(self.send('d', '依据', conversation_id)['evidence'][0]['formulas'][0]['document_id'], 383)
        switched = self.send('e', '依据', conversation_id, 383)
        self.assertEqual(switched['evidence'][0]['formulas'][0]['document_id'], 384)
        self.assertIsNone(switched['conditions']['annual_premium'])
        history = other.get(f'/api/insurance/conversations/{conversation_id}').json()
        self.assertEqual([row['answer'] for row in history['turns']], ['[382, 383]', '1225.52', '1838.28', '383', '384'])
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
