"""Project tool plugin for the fixed Hermes Gateway build."""

import asyncio
from contextvars import ContextVar
from functools import partial
import json
import logging
import os
from pathlib import Path
from threading import Lock
from weakref import WeakValueDictionary

from ..conversation_crawl import ConversationCrawlTasks, TenantCrawlAccess
from ..identity import ManagementPrincipal
from ..illustration import prepare_reader, read_external
from ..insurance_conversation import ConversationTools, _json
from ..insurance_gateway import GatewayReceipts, _PREFIX


TOOLSET = 'insurance_read'
_LOG = logging.getLogger(__name__)
_CALL = ContextVar('insurance_gateway_tool_call', default=None)


def _native_claim(session_id):
    from gateway.session_api_turn import api_execution
    from gateway.session_authorities import active_authority
    from hermes_constants import get_hermes_home

    current = api_execution.get()
    if current is None or not session_id:
        return None
    marker = current['settings'].get('ephemeral_system_prompt') or ''
    if not marker.startswith(_PREFIX):
        return None
    adapter = current['adapter']
    authority = active_authority(adapter.gateway_runner)
    root = authority.logical_owner(session_id)
    live = authority.sessions.get(root)
    if live is None:
        return None
    with live.event_stream.lock:
        execution = live.event_stream.execution.copy()
    if 'execution_generation' not in execution:
        return None
    admission = authority.persistence.admissions.get(admission_id=execution['admission_id'])
    if (admission is None or admission.principal_id != 'api' or admission.status != 'started'
            or admission.generation != execution['execution_generation']
            or admission.owner_epoch != execution['authority_epoch']
            or admission.payload['api_turn_v1']['settings']['ephemeral_system_prompt'] != marker):
        return None
    return marker.removeprefix(_PREFIX), get_hermes_home(), root, adapter, admission


class InsurancePlugin:
    def __init__(self, store, home, products, read, lookup, *, read_rates=None, crawl_tasks=None, documents=None,
                 claim=_native_claim, crawl_access=None, company_materials=None):
        self.store, self.home = store, Path(home).resolve()
        self.products, self.read, self.lookup = products, read, lookup
        self.read_rates = read_rates
        self.crawl_tasks = crawl_tasks
        self.crawl_access = crawl_access
        self.documents = documents
        self.company_materials = company_materials
        self.claim = claim
        self.locks = WeakValueDictionary()
        self.lock = Lock()

    def _bound(self, session_id):
        binding = self.claim(session_id)
        if binding is None:
            return None
        turn_id, home, native_root, adapter, admission = binding
        if Path(home).resolve() != self.home:
            return None
        saved = self.store.run(turn_id)
        if saved is None or saved['status'] != 'running':
            return None
        root = self.store._native_id(saved['conversation_id'])
        if (root != native_root
                or admission.payload['text'] != saved['message']
                or saved['run_id'] not in (None, admission.request_id)):
            return None
        context, selection = self.store.plugin_context(saved['conversation_id'], turn_id)
        if context is None:
            return None
        return saved, root, adapter, admission.request_id, context, selection

    def _crawl_tools(self, turn_id, principal):
        if self.crawl_access is None:
            return self.crawl_tasks
        return self.crawl_access.for_turn(principal, turn_id)

    def _turn_principal(self, turn_id, binding):
        if self.store.profile:
            return self.store.crawl_principal(turn_id, binding)
        return ManagementPrincipal()

    def before_model(self, *, session_id, conversation_history, **fields):
        from gateway.platforms.api_server_authority_runs import run_projection

        try:
            binding = self._bound(session_id)
            if binding is None:
                return {'action': 'block', 'message': '此保险回合缺少已登记的原生请求'}
            run, _, adapter, run_id, _, _ = binding
            turn_id, key = run['turn_id'], run['conversation_id']
            self.store.link(turn_id, run_id)
            for previous in self.store.pending(key):
                if previous['turn_id'] == turn_id or previous['execution_order'] is None:
                    continue
                state = run_projection(adapter, previous['run_id'])
                if state:
                    self.store.settle(previous['turn_id'], state)
            row, selection = self.store.plugin_context(key, turn_id)
            case_context = None
            if selection is not None:
                case_context = {field: selection[field] for field in ('case_id', 'revision')}
                product_id, conditions = selection['product_id'], selection['conditions']
            else:
                if self.store.profile and row['case_context'] is not None:
                    case_context = json.loads(row['case_context'])
                product_id, conditions = row['product_id'], json.loads(row['conditions'])
            principal = self._turn_principal(turn_id, row)
            tools = ConversationTools(self.products, self.read, self.lookup, product_id, conditions,
                                      crawl_tasks=self._crawl_tools(turn_id, principal), documents=self.documents,
                                      case_context=case_context, company_materials=self.company_materials,
                                      principal=principal)
            if run['product_id'] is not None:
                tools.select(run['product_id'])
            self.store.prepare(turn_id, tools.receipt(), conversation_history[-1]['timestamp'])
            return {'context': tools.instructions()}
        except Exception:
            _LOG.exception('保险网关准备业务回执失败')
            return {'action': 'block', 'message': '保险条件暂不可读取'}

    def tool_execution(self, *, tool_name, args, next_call, **fields):
        if tool_name not in self.names:
            return next_call(args)
        token = _CALL.set(fields)
        try:
            return next_call(args)
        finally:
            _CALL.reset(token)

    def execute(self, name, args, *, conversation_id=None, session_id=None, **fields):
        call = _CALL.get()
        binding = self._bound(session_id)
        if (binding is None or call is None or not call.get('turn_id') or not call.get('tool_call_id')
                or conversation_id != binding[1] or session_id != call.get('session_id')
                or fields.get('turn_origin') is not None):
            return _json({'error': '保险工具仅用于已登记的当前回合'})
        run, _, _, run_id, context, _ = binding
        turn_id = run['turn_id']
        with self.lock:
            lock = self.locks.get(turn_id)
            if lock is None:
                lock = self.locks[turn_id] = Lock()
        with lock:
            run = self.store.run(turn_id)
            if run['status'] != 'running' or run['run_id'] != run_id or run['candidate'] is None:
                return _json({'error': '保险回合状态暂不可用'})
            candidate = json.loads(run['candidate'])
            calls = json.loads(run['tool_calls'])
            if calls and calls[0]['turn_id'] != call['turn_id']:
                return _json({'error': '保险工具回合关联不一致'})
            principal = self._turn_principal(turn_id, context)
            tools = ConversationTools(self.products, self.read, self.lookup,
                                      candidate['product_id'], candidate['conditions'], read_rates=self.read_rates,
                                      crawl_tasks=self._crawl_tools(turn_id, principal), documents=self.documents,
                                      company_materials=self.company_materials, principal=principal,
                                      case_context={field: candidate[field] for field in ('case_id', 'revision')}
                                      if candidate.get('case_id') else None)
            tools.candidates = candidate['candidates']
            tools.result = candidate['result']
            tools.benefit_result = candidate.get('benefit_result')
            tools.evidence = [source for source in candidate['evidence']
                              if 'formulas' in source or source.get('kind') in {'product_document', 'company_materials'}]
            tools.crawl_submissions = candidate.get('crawl_tasks', [])
            handler = next(tool['handler'] for tool in tools.definitions() if tool['schema']['name'] == name)
            value = handler(args)
            self.store.record_tool(turn_id, tools.receipt(), dict(
                name=name, session_id=session_id, turn_id=call['turn_id'], tool_call_id=call['tool_call_id'],
                api_request_id=call.get('api_request_id')))
            return _json(value)

    def register(self, ctx):
        definitions = ConversationTools(None, None, None, None, {},
                                        crawl_tasks=self.crawl_access or self.crawl_tasks,
                                        documents=self.documents, company_materials=self.company_materials).definitions()
        self.names = {item['schema']['name'] for item in definitions}
        ctx.register_hook('pre_llm_call', self.before_model)
        ctx.register_middleware('tool_execution', self.tool_execution)
        for item in definitions:
            schema = item['schema']
            name = schema['name']
            ctx.register_tool(name, TOOLSET, schema, partial(self.execute, name))


def register(ctx):
    """Load insurance services and the dedicated receipt directory."""
    if os.environ.get('BAOXIAN_ENABLE_INSURANCE_GATEWAY_PLUGIN') != '1':
        return
    from ..companies import MySQLCompanyService
    from ..company_materials import CompanyMaterials
    from ..dividend.history_store import MySQLDividendHistory
    from ..documents import DocumentService
    from ..tasks import MySQLTaskService
    from ..products import MySQLProductService
    from ..storage import MinioStorage

    directory = Path(os.environ['INSURANCE_CONVERSATION_DIR']).expanduser().resolve()
    product_url = os.environ['DATABASE_URL']
    crawl_url = os.environ['CRAWL_DATABASE_URL']
    storage = MinioStorage(
        os.environ.get('MINIO_ENDPOINT', '127.0.0.1'), int(os.environ.get('MINIO_PORT', '9000')),
        os.environ.get('MINIO_USE_SSL', 'false') == 'true', os.environ['MINIO_ACCESS_KEY'],
        os.environ['MINIO_SECRET_KEY'], os.environ.get('MINIO_BUCKET', 'baoxian-documents'),
    )
    products = MySQLProductService(product_url, crawl_url)
    documents = DocumentService(product_url, crawl_url, storage)
    reader = prepare_reader(documents, product_url)
    rates = prepare_reader(documents, product_url, include_formulas=False)
    tenant = os.environ.get('BAOXIAN_GATEWAY_TENANT')
    store = GatewayReceipts(directory, tenant_id=tenant, runtime_id=os.environ.get('BAOXIAN_GATEWAY_RUNTIME'))
    companies = MySQLCompanyService(product_url)
    company_materials = CompanyMaterials.from_env(os.environ, companies, products, documents,
                                                  MySQLTaskService(crawl_url), MySQLDividendHistory(product_url))
    crawl_access = None
    if tenant is not None and os.environ.get('INSURANCE_CRAWL_ENABLED') == '1':
        from ..client_credentials import ClientCredentials
        from ..queue import OnDemandBullMQTaskQueue
        from ..settings import MySQLSettingsService

        queue = OnDemandBullMQTaskQueue(os.environ['REDIS_URL'],
                                       os.environ.get('CRAWL_QUEUE_NAME', '').strip() or 'crawl')
        tasks = MySQLTaskService(crawl_url, settings=MySQLSettingsService(crawl_url), queue=queue)
        credentials = ClientCredentials(Path(os.environ['INSURANCE_IDENTITY_DB']))
        crawl_access = TenantCrawlAccess.from_env(
            os.environ, tasks, companies, products, credentials=credentials,
        )
    plugin = InsurancePlugin(store, directory / 'hermes-home', products,
                             lambda product_id: asyncio.run(reader(product_id)), read_external,
                             read_rates=lambda product_id: asyncio.run(rates(product_id)),
                             crawl_tasks=ConversationCrawlTasks.from_env(os.environ) if tenant is None else None,
                             documents=documents, crawl_access=crawl_access, company_materials=company_materials)
    plugin.register(ctx)
