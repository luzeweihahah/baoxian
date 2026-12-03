"""Opt-in with the pinned Hermes checkout and the backend dependencies on PYTHONPATH."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_hermes_host import loopback_model
from baoxian_api.illustration_chat import ChatInput, chat_from_env


@unittest.skipUnless(os.getenv('BAOXIAN_HERMES_SMOKE') == '1', 'requires pinned Hermes')
class IllustrationHermesTest(unittest.TestCase):
    def test_one_turn_runs_the_selected_product(self):
        args = dict(age=0, payment_years=3, annual_premium='2000')
        replies = [(200, dict(tool_calls=[dict(id='test', type='function',
                   function=dict(name='insurance_illustration', arguments=json.dumps(args)))])),
                   (200, dict(content='未提供可用产品资料。'))]
        with TemporaryDirectory() as directory, loopback_model(replies) as (port, _):
            path = Path(directory) / 'provider.json'
            path.write_text(json.dumps(dict(provider='custom', api_mode='chat_completions',
                base_url=f'http://127.0.0.1:{port}/v1', model='baoxian-loopback',
                api_key='loopback-fake-key', max_iterations=4, run_budget_seconds=45)))
            chat = chat_from_env({'ILLUSTRATION_PROVIDER_CONFIG': str(path)})
            response = chat(7, [], ChatInput(question='0岁，年交两千，交三年，给出完整演示表'), None)
        self.assertEqual(response['result']['product_id'], 7)
        self.assertEqual(response['result']['conditions']['annual_premium'], '2000')
        self.assertEqual(response['result']['rows'][2]['cumulative_premium'], '6000')
