import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from baoxian_api.agent_runtime.runtime import run_numeric_table_task
from baoxian_api.agent_runtime.formula_extraction import run_formula_extraction, SKILL_NAME
from baoxian_api.codex_checks import digest, encode
from baoxian_api.codex_release import export_sources, freeze, audit, publish, fingerprint
from baoxian_api.codex_session import run_external
from baoxian_api.documents import DocumentService
from baoxian_api.published_materials import prepare_reader, pointer, object_key
from test_agent_runtime import _case, bind_inputs, _enumeration_args
from test_formula_extraction import text_document
from test_numeric_pdf_layout import pdf_with_content


class ExternalSessions(unittest.IsolatedAsyncioTestCase):
    def test_no_default_model_or_arbitrary_actions(self):
        with self.assertRaisesRegex(ValueError, 'external_codex_session_required'):
            run_external('', '', {'model':'unused'}, 'task', [])
        with self.assertRaisesRegex(ValueError, 'unknown_external_action'):
            run_external('', '', dict(transport='plan', calls=[dict(name='shell')]), 'task', [])
        self.assertEqual(run_external('', '', dict(transport='plan',calls=[{'finish':True}]),
                                      'task', [])['status'], 'incomplete')

    def test_plan_runs_real_numeric_tools_in_order(self):
        pdf, layout = bind_inputs(_case('controlled-enumeration'))
        ev = {'page':1, 'bbox':[35,42,175,51]}
        plan = [dict(name='describe_numeric_layout'),
                dict(name='convert_numeric_tables', arguments=_enumeration_args({'$result':[0,'version_id']},ev)),
                dict(name='submit_numeric_table_result',
                     arguments=dict(conversion_id={'$result':[1,'conversion_id']}, evidence=[ev])),
                {'finish':True}]
        with tempfile.TemporaryDirectory() as tmp:
            result = run_numeric_table_task(task_id='external',goal='normalize',pdf=pdf,layout=layout,
                                            task_dir=tmp,session_config=dict(transport='plan',calls=plan))
        self.assertTrue(result['submitted_this_run'])
        self.assertEqual(result['status'],'partial')
        self.assertTrue(result['submission']['result']['unresolved'])

    async def test_formula_session_without_local_provider(self):
        plan = [dict(name='skill_view',arguments={'name':SKILL_NAME}),
                dict(name='list_formula_sources'),
                dict(name='read_formula_layout',arguments=dict(document_id=3,page=1)),
                dict(name='submit_formula_draft',arguments=dict(formulas=[],coverage=[])),
                {'finish':True}]
        data = dict(product_id=1,termsno='test',documents=[text_document(3,'clause','scope')])
        with patch.dict('os.environ',{},clear=True):
            receipt = await run_formula_extraction(data,task_id='draft',session_config=dict(transport='plan',calls=plan))
        self.assertTrue(receipt['skill']['loaded'])
        self.assertEqual(receipt['external']['status'],'completed')
        self.assertTrue(receipt['draft']['reading_scope'])


class Storage:
    def __init__(self):
        self.data = {}

    async def get_if_present(self,key):
        if key in self.data:
            return await self.get(key)

    async def get(self,key):
        return dict(body=self.data[key],etag=digest(self.data[key]))

    async def put_if_absent(self,key,body,content_type):
        if key in self.data:
            return False
        self.data[key] = body
        return True

    async def put_if_match(self,key,body,content_type,etag):
        if digest(self.data[key]) != etag:
            return False
        self.data[key] = body
        return True


class Docs(DocumentService):
    def __init__(self):
        super().__init__('mysql://localhost/product','mysql://localhost/crawl',Storage())
        self.pdf = pdf_with_content(b'BT /F1 10 Tf 40 150 Td (120.00) Tj ET')
        self.rows = [dict(id=9,type='rate_table',sha256=digest(self.pdf))]

    async def _current_layout_documents(self,pid):
        return self.rows

    async def get_file(self,doc):
        return {'body':self.pdf}


class ProductBoundary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source, self.blind = root/'source', root/'blind'
        self.blind.mkdir()
        self.docs = Docs()
        self.reader = prepare_reader(self.docs)
        await export_sources(self.docs,1,self.source)
        m = dict(quantity='annual_premium',denominator='sum_assured',basis=1000,unit='CNY')
        self.ref = dict(page=1,bbox=[20,30,110,60],conditions=dict(age=40),measure=m,status='value',value='120')
        self.write_ref()
        self.item = dict(mode='numeric',source_sha256=digest(self.docs.pdf),page_count=1,semantics=dict(measure=m))
        self.scope = dict(not_applicable={k:'fixture' for k in ['clause','prospectus','cash_value_table']},
                          unresolved=[],no_formula_reason='fixture')
        review = dict(reviewer='independent',documents={'9':self.item},formulas=[],**self.scope)
        (self.blind/'review.json').write_bytes(encode(review))
        self.pin = freeze(self.source,self.blind)
        t = dict(table_id='a',page=1,row_count=1,column_count=1,x_edges=[20,110],y_edges=[30,60])
        region = dict(table_id='a',rows=[0,1],columns=[0,1],exclude_rows=[],row_axes=[],column_axes=[],
                      column_conditions={},cells=[['120.00']],evidence=[])
        segment = dict(id='s',regions=[region],conditions=dict(age=40),measure=m,evidence=[])
        self.result = dict(schema='numeric-table-v2',physical_tables=[t],segments=[segment],
                           unresolved=[],status='complete')
        record = dict(artifact_id=3,source=dict(product_id=1,document_id=9,source_sha256=digest(self.docs.pdf)),
                      result=self.result)
        self.staged = (self.docs.rows,{},dict(formulas=[],gaps=[],rates=[record],cash_values=[]))
        self.candidate = dict(product_id=1,author='builder',documents={'9':self.item['semantics']},
                              inputs=fingerprint(*self.staged),**self.scope)

    def write_ref(self):
        with gzip.open(self.blind/'9.jsonl.gz','wb') as out:
            out.write(encode(self.ref))

    def check(self):
        return audit(1,self.staged,self.blind,self.pin,self.candidate)

    async def test_text_release_readback_never_calls_parser_or_loads_original(self):
        from baoxian_api.documents import _parse_text_layout
        from baoxian_api.published_materials import read_text
        source, blind = self.source.parent/'pdf', self.source.parent/'audit'
        blind.mkdir()
        self.docs.pdf = pdf_with_content(b'BT /F1 12 Tf 40 165 Td (1.1 Coverage) Tj ET '
                                         b'BT /F1 10 Tf 40 145 Td (Covered.) Tj ET')
        sha = digest(self.docs.pdf)
        self.docs.rows = [dict(id=7,type='clause',sha256=sha)]
        await export_sources(self.docs,1,source)
        scope = dict(not_applicable={k:'fixture' for k in ['prospectus','rate_table','cash_value_table']},
                     unresolved=[],no_formula_reason='No calculation in this paragraph')
        meaning = dict(sections=[[1,1,'1.1 Coverage','1.1']])
        item = dict(mode='sections',page_count=1,source_sha256=sha,semantics=meaning)
        (blind/'review.json').write_bytes(encode(dict(reviewer='blind',documents={'7':item},
                                                      formulas=[],**scope)))
        pin = freeze(source,blind)
        body = encode(_parse_text_layout(self.docs.pdf,7,'terms',sha))
        staged = self.docs.rows, {'7':body}, dict(formulas=[],rates=[],cash_values=[],gaps=[])
        candidate = dict(product_id=1,author='builder',documents={'7':meaning},
                         inputs=fingerprint(*staged),**scope)
        loads=json.loads
        with patch('json.loads',wraps=loads) as parsed:
            report = audit(1,staged,blind,pin,candidate)
            self.assertEqual(sum(call.args[0]==body for call in parsed.call_args_list),1)
        await publish(self.docs,staged,report)
        with patch.object(self.docs,'get_file',side_effect=AssertionError), \
                patch.object(self.docs,'parse_document',side_effect=AssertionError), \
                patch.object(self.docs,'get_saved_layout',side_effect=AssertionError):
            with patch('json.loads',wraps=loads) as parsed:
                saved = await read_text(self.docs,1,7)
                self.assertEqual(sum(call.args[0]==body for call in parsed.call_args_list),1)
            self.assertEqual(saved['sections'][0]['heading'],'1.1 Coverage')
            self.assertEqual(saved['source_sha256'],sha)

    async def test_only_published_snapshot_and_fail_closed(self):
        self.assertTrue((await self.reader(1))['gaps'])
        report = self.check()
        await publish(self.docs,self.staged,report)
        self.assertEqual(await self.reader(1),self.staged[-1])
        with self.assertRaisesRegex(ValueError,'concurrent_release'):
            await publish(self.docs,self.staged,report)
        self.docs.rows[0]['sha256'] = 'f'*64
        self.assertTrue((await self.reader(1))['gaps'])
        self.docs.rows[0]['sha256'] = digest(self.docs.pdf)
        self.docs.storage.data[object_key(1,report['snapshot'])] = b'{}'
        self.assertTrue((await self.reader(1))['gaps'])

    async def test_corrupted_witness_and_original_mismatch(self):
        self.ref['value'] = '121'
        self.write_ref()
        with self.assertRaisesRegex(ValueError,'numeric_witness_changed'):
            self.check()
        with self.assertRaisesRegex(ValueError,'original_amount_ambiguous'):
            freeze(self.source,self.blind)

    async def test_wrong_semantics_even_with_identical_amount_or_updated_pin(self):
        self.candidate['author'] = 'independent'
        with self.assertRaisesRegex(ValueError,'separate_reviewer'):
            self.check()
        self.candidate['author'] = 'builder'
        self.result['segments'][0]['conditions']['age'] = 41
        with self.assertRaisesRegex(ValueError,'candidate_changed'):
            self.check()
        self.candidate['inputs'] = fingerprint(*self.staged)
        with self.assertRaisesRegex(ValueError,'displaced_key'):
            self.check()
        self.assertNotIn(pointer(1),self.docs.storage.data)

    async def test_amount_and_position_changes_rejected(self):
        self.result['segments'][0]['regions'][0]['cells'] = [['120.01']]
        self.candidate['inputs'] = fingerprint(*self.staged)
        with self.assertRaisesRegex(ValueError,'amount_or_blank_mismatch'):
            self.check()
        self.result['physical_tables'][0]['x_edges'][1] = 111
        self.candidate['inputs'] = fingerprint(*self.staged)
        with self.assertRaisesRegex(ValueError,'displaced_key'):
            self.check()
