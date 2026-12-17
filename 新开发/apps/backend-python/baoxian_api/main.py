import os
from pathlib import Path
import sqlite3

from .app import create_app
from .dividend.history_store import MySQLDividendHistory
from .client_credentials import ClientCredentials
from .quote_cases import QuoteCases
from .companies import MySQLCompanyService
from .company_materials import CompanyMaterials
from .products import MySQLProductService
from .settings import MySQLSettingsService
from .review_reporter import MySQLReviewReporter
from .documents import DocumentService
from .dividend.notices import PublishedNotices
from .storage import MinioStorage
from .schedules import MySQLScheduleService
from .tasks import MySQLTaskService
from .queue import OnDemandBullMQTaskQueue
from .index_refresh import IndexRefreshScheduler


def build_from_env(env):
    token = env.get("INTERNAL_API_TOKEN", "").strip()
    database_url = env.get("DATABASE_URL", "").strip()
    crawl_database_url = env.get("CRAWL_DATABASE_URL", "").strip()
    redis_url = env.get("REDIS_URL", "").strip()
    if not token:
        raise ValueError("缺少 INTERNAL_API_TOKEN")
    if not database_url:
        raise ValueError("缺少 DATABASE_URL")
    if not crawl_database_url:
        raise ValueError("缺少 CRAWL_DATABASE_URL")
    if not redis_url:
        raise ValueError("缺少 REDIS_URL")
    identity_db = env.get("INSURANCE_IDENTITY_DB", "").strip()
    client_credentials = None
    quote_cases = None
    if identity_db:
        client_credentials = ClientCredentials(Path(identity_db))
        try:
            client_credentials.check_ready()
        except sqlite3.Error as error:
            raise ValueError("INSURANCE_IDENTITY_DB 必须指向已初始化的凭证库") from error
        business_db = env.get('INSURANCE_BUSINESS_DB', '').strip()
        quote_cases = QuoteCases(Path(business_db) if business_db else client_credentials.path.with_suffix('.quotes.sqlite3'))
    settings = MySQLSettingsService(crawl_database_url)
    queue = OnDemandBullMQTaskQueue(redis_url, env.get('CRAWL_QUEUE_NAME', '').strip() or 'crawl')
    storage = MinioStorage(env.get('MINIO_ENDPOINT', '127.0.0.1'), int(env.get('MINIO_PORT', '9000')), env.get('MINIO_USE_SSL', 'false') == 'true', env.get('MINIO_ACCESS_KEY', 'baoxian'), env.get('MINIO_SECRET_KEY', 'baoxian_minio_dev'), env.get('MINIO_BUCKET', 'baoxian-documents'))
    tasks = MySQLTaskService(crawl_database_url, settings=settings, queue=queue, product_database_url=database_url)
    from .published_materials import prepare_reader
    from .illustration_chat import chat_from_env, provider_config_from_env
    from .insurance_conversation import ConversationService
    from .agent_runtime.conversation_host import HermesSessions, conversation_runner, prepare_conversation_home
    documents = DocumentService(database_url, crawl_database_url, storage)
    companies = MySQLCompanyService(database_url)
    products = MySQLProductService(database_url, crawl_database_url, published_ids=storage.published_ids)
    dev = Path(__file__).resolve().parents[3]
    from .local_delivery import delivery_view
    local = (dev/'.runtime/codex-cutover-20261212/active.json').is_file()
    dividend_history = MySQLDividendHistory(database_url)
    company_materials = CompanyMaterials.from_env(env, companies, products, documents, tasks, dividend_history)
    directory = env.get('INSURANCE_CONVERSATION_DIR', '').strip()
    load_config = provider_config_from_env(env)
    conversations = None
    if directory:
        state_dir = Path(directory).expanduser().resolve()
    if directory and load_config:
        home = state_dir / 'hermes-home'
        prepare_conversation_home(home)
        conversations = ConversationService(state_dir, conversation_runner(load_config, home), HermesSessions(home),
                                            documents=documents,
                                            company_materials=company_materials)
    gateway_url = env.get('INSURANCE_GATEWAY_URL', '').strip()
    if gateway_url and not directory:
        raise ValueError('INSURANCE_GATEWAY_URL requires INSURANCE_CONVERSATION_DIR')
    if directory:
        from .agent_runtime.gateway_client import GatewayClient
        from .insurance_gateway import GatewayConversationService

        gateway_key = env.get('INSURANCE_GATEWAY_API_KEY', '').strip()
        if not gateway_key:
            raise ValueError('INSURANCE_CONVERSATION_DIR requires INSURANCE_GATEWAY_API_KEY')
        gateway = GatewayClient(gateway_url or 'http://127.0.0.1:8642', gateway_key, timeout=10)
        conversations = GatewayConversationService(state_dir, gateway, legacy=conversations,
                                                   published_edition=env.get('INSURANCE_PUBLISHED_EDITION') or None)
    tenant_conversations = None
    profiles_file = env.get('INSURANCE_HERMES_PROFILES', '').strip()
    if profiles_file:
        from .agent_runtime.gateway_client import GatewayClient
        from .insurance_gateway import GatewayConversationService
        from .insurance_profiles import load_profiles

        if client_credentials is None:
            raise ValueError('INSURANCE_HERMES_PROFILES requires INSURANCE_IDENTITY_DB')
        profiles = load_profiles(profiles_file, legacy_directory=directory, legacy_gateway_url=gateway_url)
        services = {}
        for tenant, profile in profiles.items():
            legacy = None
            if load_config:
                legacy = ConversationService(
                    profile.directory, conversation_runner(load_config, profile.home), HermesSessions(profile.home),
                    documents=documents, profile=(tenant, profile.runtime_id), cases=quote_cases,
                    company_materials=company_materials,
                )
            services[tenant] = GatewayConversationService(
                profile.directory, GatewayClient(profile.gateway_url, profile.gateway_key(env), timeout=10),
                tenant_id=tenant, runtime_id=profile.runtime_id, cases=quote_cases, legacy=legacy,
            )

        def tenant_conversations(principal):
            service = services.get(principal.tenant_id)
            return service.for_principal(principal) if service is not None else None

    from .insurance_scripts import MySQLScriptService
    dividend_snapshots = env.get('BAOXIAN_DIVIDEND_SNAPSHOT_DIR', '').strip()
    return create_app(internal_api_token=token,
                      delivery_view=(lambda rows: delivery_view(dev, rows, storage)) if local else None,
                      dividend_notices=PublishedNotices(Path(dividend_snapshots).expanduser() if dividend_snapshots else None),
                      dividend_history=dividend_history, company_materials=company_materials,
                      script_service=MySQLScriptService(database_url),
                      client_credentials=client_credentials,
                      quote_cases=quote_cases,
                      tenant_conversations=tenant_conversations,
                      illustration_reader=prepare_reader(documents, database_url),
                      illustration_rate_reader=prepare_reader(documents, database_url, include_formulas=False),
                      illustration_chat=chat_from_env(env), conversation_service=conversations, refresh_scheduler=IndexRefreshScheduler(crawl_database_url, settings, tasks), review_service=MySQLReviewReporter(crawl_database_url, database_url), document_service=documents, company_service=companies, product_service=products, settings_service=settings, schedule_service=MySQLScheduleService(crawl_database_url, queue), task_service=tasks)


def create_application():
    directory = os.environ.get('INSURANCE_CONVERSATION_DIR', '').strip()
    if directory and os.environ.get('ILLUSTRATION_PROVIDER_CONFIG'):
        # Hermes auxiliary configuration and state follows the same isolated profile as its transcript.
        os.environ['HERMES_HOME'] = str(Path(directory).expanduser().resolve() / 'hermes-home')
    return build_from_env(os.environ)
