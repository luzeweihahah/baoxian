
"""Opt-in fixed Hermes → MinIO → MySQL command regression with a loopback model."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import skipUnless
from unittest.mock import patch

from minio.deleteobjects import DeleteObject

from baoxian_api.storage import MinioStorage
import test_formula_workflow
from test_hermes_host import loopback_model


def tool_call(name, arguments):
    return (200, {'tool_calls': [{'id': name + str(arguments.get('page', '')), 'type': 'function',
                                  'function': {'name': name, 'arguments': json.dumps(arguments)}}]})


@skipUnless(os.getenv('BAOXIAN_FORMULA_HERMES_E2E') == '1', 'requires pinned Hermes and isolated MinIO')
class FormulaWorkflowHermesTests(test_formula_workflow.FormulaWorkflowFixture):
    def test_real_hermes_cli_reads_skill_and_idempotently_saves_to_sql(self):
        home = self.root / 'hermes'
        home.mkdir()
        (home / 'config.yaml').write_text(
            "tools:\n  tool_search:\n    enabled: 'off'\n"
            "model:\n  context_length: 65536\n"
            "memory:\n  memory_enabled: false\n  user_profile_enabled: false\n"
            "auxiliary:\n  background_review:\n    enabled: false\n",
            encoding='utf-8',
        )
        bucket = self.termsno
        self.enterContext(patch.dict(os.environ, {'DATABASE_URL': self.url, 'MINIO_BUCKET': bucket,
                                                  'HERMES_DISABLE_LAZY_INSTALLS': '1', 'PYTHONIOENCODING': 'utf-8'}))
        env = os.environ
        store = MinioStorage(env['MINIO_ENDPOINT'], int(env['MINIO_PORT']), env.get('MINIO_USE_SSL') == 'true',
                             env['MINIO_ACCESS_KEY'], env['MINIO_SECRET_KEY'], bucket)

        def remove_bucket():
            if store.client.bucket_exists(bucket):
                objects = store.client.list_objects(bucket, recursive=True)
                errors = list(store.client.remove_objects(bucket, (DeleteObject(obj.object_name) for obj in objects)))
                self.assertEqual(errors, [])
                store.client.remove_bucket(bucket)

        self.addCleanup(remove_bucket)

        async def prepare_inputs():
            for key, body in self.storage.objects.items():
                await store.put(key, body, 'application/pdf')
            return await self.inputs.prepare(self.termsno)

        prepared = asyncio.run(prepare_inputs())
        block = prepared['documents'][0]['layout']['blocks'][0]['block_id']
        target = {'document_id': self.document}
        page = {**target, 'page': 1}
        replies = [
            tool_call('skill_view', {'name': 'insurance-formula-extraction'}),
            tool_call('list_formula_sources', {}),
            tool_call('read_formula_layout', target),
            tool_call('read_formula_layout', page),
            tool_call('read_formula_original', page),
            tool_call('submit_formula_draft', self.submission(block)),
            (200, {'content': 'Submitted.'}),
        ]
        config = self.root / 'provider.json'
        output = Path(env.get('BAOXIAN_FORMULA_EVIDENCE_DIR', str(self.root / 'runs'))) / self.termsno
        with loopback_model(replies * 2) as (port, requests):
            config.write_text(json.dumps({
                'provider': 'custom', 'api_mode': 'chat_completions', 'model': 'baoxian-loopback',
                'base_url': f'http://127.0.0.1:{port}/v1', 'api_key': 'loopback-fake-key',
                'max_iterations': 12, 'run_budget_seconds': 90, 'enabled_toolsets': ['skills'],
            }), encoding='utf-8')
            command = [sys.executable, '-m', 'baoxian_api.formula_workflow']
            args = ['extract', self.termsno, '--provider-config', str(config),
                    '--hermes-home', str(home), '--output-dir', str(output)]
            receipts = []
            for _ in range(2):
                run = subprocess.run([*command, *args], capture_output=True, encoding='utf-8', timeout=120,
                                     cwd=Path(__file__).resolve().parents[1])
                new_paths = set(output.glob('formula-*/receipt.json')) - {path for path, _ in receipts}
                self.assertEqual(len(new_paths), 1, run.stderr)
                path, = new_paths
                receipt = json.loads(path.read_text(encoding='utf-8'))
                self.assertEqual(run.returncode, 0, receipt.get('failure') or receipt['extraction']['hermes'])
                self.assertTrue(receipt['extraction']['skill']['loaded'])
                self.assertTrue(receipt['complete'])
                self.assertEqual(receipt['status'], 'saved')
                self.assertEqual([item['name'] for item in receipt['extraction']['hermes']['tool_calls']],
                                 [reply[1]['tool_calls'][0]['function']['name'] for reply in replies[:-1]])
                self.assertEqual(receipt['formulas'][0]['evidence_pages'][0]['page_number'], 1)
                self.assertEqual(receipt['formulas'][0]['evidence_pages'][0]['status'], 'read')
                receipts.append((path, receipt))
                print(f'Formula CLI evidence {path}')
            self.assertEqual(len(requests), 14)
        (_, first), (_, second) = receipts
        self.assertEqual(first['saved_formula_ids'], second['saved_formula_ids'])
        first_rule, = first['formulas']
        self.assertEqual(second['formulas'], [first_rule])
        run = subprocess.run([*command, 'read', str(self.product)], capture_output=True, encoding='utf-8',
                             timeout=30, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(run.returncode, 0, run.stderr)
        readback = json.loads(run.stdout)
        self.assertEqual(readback, {'product_id': self.product, 'formulas': [first_rule]})
        print(f'Product {self.product}, document {self.document}, formula {first_rule["id"]}, '
              f'layout {first_rule["evidence"][0]["layout_sha256"]}')
