import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from baoxian_api.insurance_gateway import GatewayConversationService
from baoxian_api.insurance_conversation import TurnInput
from baoxian_api.identity import TenantPrincipal
from baoxian_api.local_delivery import search
from baoxian_api.published_turn import PREFIX

EDITION='a'*64


class PublishedTurnTests(unittest.TestCase):
    def setUp(self):
        directory=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.gateway=g=Mock()
        g.create_session.return_value={'session':{'id':'native-1'}}
        g.start_run.return_value={'run_id':'r1'}
        g.run_status.return_value=dict(status='completed',run_id='r1',session_id='native-1',
                                       output='已查到年度记录',created_at=123)
        self.tool=PREFIX+'query_insurance_years'
        self.events=[dict(event='tool.started',run_id='r1',tool_call_id='call',tool=self.tool),
                     dict(event='tool.completed',run_id='r1',tool_call_id='call',tool=self.tool,error=False)]
        g.run_events.return_value=self.events
        self.fn=dict(name=self.tool,arguments=json.dumps(dict(product_id=1,conditions={'age':35},years=[3])))
        g.read_session_history.return_value={'data':[
            dict(role='user',content='第3年',timestamp=124),
            dict(role='assistant',tool_calls=[dict(id='call',function=self.fn)],timestamp=125),
            dict(role='tool',tool_call_id='call',tool_name=self.tool,content='{}',timestamp=126),
            dict(role='assistant',content='已查到年度记录',timestamp=127)]}
        self.service=GatewayConversationService(directory,g,tenant_id='a',runtime_id='instance',
                                                published_edition=EDITION,wait_seconds=0)
        self.web=self.service.for_principal(TenantPrincipal(tenant_id='a',principal_id='u',client_id='browser'))
        self.req=TurnInput(request_id='one',message='第3年',intent='year',product_id=1,edition=EDITION,
                           trial_conditions={'age':35})

    def send(self,**fields):
        return self.web.submit(self.req.model_copy(update=fields), Mock(), None, None)

    def test_published_success_history_ownership_and_replay(self):
        turn=json.loads(self.send().body)
        self.assertEqual(turn['status'],'completed')
        self.assertEqual(turn['tool_receipts'][0]['years'],[3])
        self.assertEqual(turn['answer'],'已查到年度记录')
        self.assertEqual(self.web.history('native-1')['turns'],[turn])
        self.assertEqual(json.loads(self.send().body),turn)
        self.gateway.start_run.assert_called_once()
        self.assertEqual(self.send(message='第4年').status_code,409)
        self.assertEqual(self.send(product_id=2,conversation_id='native-1',request_id='two').status_code,409)
        peer=self.service.for_principal(TenantPrincipal(tenant_id='a',principal_id='other',client_id='browser'))
        self.assertEqual(peer.history('native-1').status_code,404)

    def test_different_edition(self):
        self.assertEqual(self.send(edition='0'*64).status_code,409)
        self.gateway.start_run.assert_not_called()

    def test_unconfirmed_amount_is_not_committed(self):
        self.events.clear()
        self.assertEqual(self.send().status_code,503)
        self.assertIsNone(self.web.history('native-1')['product_id'])

    def test_wrong_session(self):
        self.gateway.run_status.return_value['session_id']='other'
        self.assertEqual(self.send().status_code,503)

    def test_wrong_product(self):
        self.fn['arguments']='{"product_id":2}'
        self.assertEqual(self.send().status_code,503)

    def test_wrong_conditions(self):
        self.fn['arguments']='{"product_id":1,"conditions":{"age":37}}'
        self.assertEqual(self.send().status_code,503)

    def test_failed_call(self):
        self.events[-1]['error']=True
        self.assertEqual(self.send().status_code,503)

    def test_general_question(self):
        self.events.clear()
        data=self.gateway.read_session_history.return_value['data']
        del data[1:3]
        self.assertEqual(self.send(intent='general').status_code,200)

    def test_search_matches_route_or_source_without_substrings(self):
        rows=[dict(id=i,name='同名',company='公司',source_id=str(i)) for i in (1,10,21)]
        rows[1]['source_id']='e45a119e-54de-4799-9afb-cfa1f315f107'
        self.assertEqual(search(rows,'#1'),rows[:1])
        self.assertEqual(search(rows,'1'),rows[:1])
        self.assertEqual(search(rows,rows[1]['source_id']),rows[1:2])
        self.assertEqual(search(rows,'同名'),rows)
        self.assertEqual(search(rows,'9'),[])
