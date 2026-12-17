from datetime import date, datetime, timezone
import asyncio
import logging
from contextlib import asynccontextmanager
import json
import platform
from secrets import compare_digest
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, Path, Query
from fastapi.responses import JSONResponse, StreamingResponse, Response, HTMLResponse
from urllib.parse import quote
from fastapi.exceptions import RequestValidationError
from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator
from starlette.routing import Match

from .review_reporter import ReviewItemNotFoundError, ReviewItemAlreadyResolvedError, InvalidReviewResolutionError
from .documents import (
    DocumentNotFoundError, DocumentOriginalIntegrityError, DocumentSourceNotFoundError, NumericLayoutError, TextLayoutError,
    UnsupportedNumericDocumentError, UnsupportedTextDocumentError, LayoutStorageError,
    SavedLayoutNotFoundError, UnsupportedLayoutDocumentError,
)
from .companies import CompanyNotFoundError, DuplicateCompanyError
from .company_material_routes import mount_company_materials
from .company_profile import CompanyProfileUnavailable
from .company_materials import CompanyMaterials
from .conversation_materials import ProductDocumentRead
from .products import ProductNotFoundError
from .illustration_chat import ChatInput
from .insurance_conversation import conversation_router
from .client_credentials import ClientCredentials, is_client_token
from .identity import ManagementPrincipal, Principal, TenantPrincipal
from .insurance_service import InsuranceService, InvalidProductQuery, product_identity
from .product_distribution import ASSOCIATION_CATEGORIES, DistributionSalesStatus, ProductDistribution
from .quote_cases import CaseError, QuoteCases
from .quote_case_routes import mount_quote_cases
from .dividend.notices import NoticeReader, PublishedNotices
from .dividend.queries import (
    DividendHistory, DividendHistoryUnavailable, DividendSummary, company_dividend_summary,
    add_edition_formula_evidence, product_dividends, series_dividends, validate_report_year,
)
from .dividend.routes import mount_dividends
from .illustration import Conditions, RateConditions, illustration, read_external
from .illustration_tools import YearsInput, calculate_premium, full_illustration, query_years
from .benefits import BenefitInput, BenefitResult, Key as BenefitGroupKey
from .benefit_requirements import BenefitRequirements
from .schedules import DuplicateScheduleError, ScheduleNotFoundError
from .tasks import AssociationDisabledError, QueueUnavailableError, TaskNotControllableError, TaskNotFoundError


def authenticated_principal(request: Request) -> Principal:
    return request.state.principal


AuthenticatedPrincipal = Annotated[Principal, Depends(authenticated_principal)]
DividendReportYear = Annotated[int, Query(ge=1000, le=9999), AfterValidator(validate_report_year)]

_IDENTITY_QUERY = {"tenant_id", "tenantId", "principal_id", "principalId", "client_id", "clientId"}
_IDENTITY_HEADERS = {"x-tenant-id", "x-principal-id", "x-client-id"}


class CompanyInput(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    officialSiteUrl: str | None = Field(default=None, max_length=1024)
    documentEntryUrl: str | None = Field(default=None, max_length=1024)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value):
        if not value.strip():
            raise ValueError("公司名称不能为空")
        return value

    @field_validator("officialSiteUrl", "documentEntryUrl")
    @classmethod
    def http_url(cls, value):
        if value is not None:
            value = value.strip()
            if value and not value.lower().startswith(("http://", "https://")):
                raise ValueError("必须是 http(s) 地址")
        return value


class ProductCorrection(BaseModel):
    name: str | None = None
    salesStatus: Literal['on_sale', 'off_sale', 'disabled', 'stopped', 'unknown'] | None = None
    correctionNote: str | None = None

    @model_validator(mode='before')
    @classmethod
    def validate_input(cls, value):
        if not isinstance(value, dict) or not any(key in value for key in ('name', 'salesStatus', 'correctionNote')):
            raise ValueError('至少提供一个更正项')
        for key in ('name', 'salesStatus', 'correctionNote'):
            if key in value and value[key] is None:
                raise ValueError('更正项不能为 null')
        return value

    @field_validator('name', 'correctionNote')
    @classmethod
    def clean_text(cls, value, info):
        value = value.strip()
        if (info.field_name == 'name' and (not value or len(value) > 255)) or (info.field_name == 'correctionNote' and len(value) > 2000):
            raise ValueError('更正内容无效')
        return value


class IndexTaskInput(BaseModel):
    type: Literal['association_index']
    category: str
    maxPages: int | None = Field(default=None, strict=True, ge=1, le=1000)
    saleAfter: str | None = None

    @field_validator('maxPages', 'saleAfter', mode='before')
    @classmethod
    def reject_null_scope(cls, value):
        if value is None:
            raise ValueError('可选范围不能为 null')
        return value

    @field_validator('category')
    @classmethod
    def valid_category(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('类别不能为空')
        return value

    @field_validator('saleAfter')
    @classmethod
    def valid_sale_date(cls, value):
        if value is not None and (len(value) != 10 or date.fromisoformat(value).isoformat() != value):
            raise ValueError('销售日期无效')
        return value


class CompanyDocumentsTaskInput(BaseModel):
    type: Literal['company_documents']
    companyId: int = Field(gt=0)
    productIds: list[Annotated[int, Field(gt=0)]] | None = Field(default=None, min_length=1)

    @field_validator('productIds', mode='before')
    @classmethod
    def reject_null_product_ids(cls, value):
        if value is None:
            raise ValueError('产品范围不能为 null')
        return value


class CompanySiteDiscoveryInput(BaseModel):
    type: Literal['company_site_discovery']
    companyIds: list[Annotated[int, Field(gt=0)]] | None = Field(default=None, min_length=1)

    @field_validator('companyIds', mode='before')
    @classmethod
    def reject_null_company_ids(cls, value):
        if value is None:
            raise ValueError('公司范围不能为 null')
        return value


class SettingsUpdate(BaseModel):
    globalConcurrency: int | None = Field(default=None, strict=True, ge=1, le=10)
    domainIntervalMs: int | None = Field(default=None, strict=True, ge=100, le=60000)
    requestTimeoutMs: int | None = Field(default=None, strict=True, ge=1000, le=120000)
    retryAttempts: int | None = Field(default=None, strict=True, ge=0, le=10)
    indexRefreshMinutes: int | None = Field(default=None, strict=True, ge=1, le=525600)
    associationCrawlEnabled: bool | None = Field(default=None, strict=True)

    @model_validator(mode='before')
    @classmethod
    def validate_input(cls, value):
        keys = ('globalConcurrency', 'domainIntervalMs', 'requestTimeoutMs', 'retryAttempts', 'indexRefreshMinutes', 'associationCrawlEnabled')
        if not isinstance(value, dict) or not any(key in value for key in keys):
            raise ValueError('至少提供一个设置项')
        if any(key in value and value[key] is None for key in keys):
            raise ValueError('设置项不能为 null')
        return value



class ReviewResolution(BaseModel):
    action: Literal['merge', 'new', 'assign', 'ignore', 'adopt', 'keep', 'select_site']
    productId: int | None = Field(default=None, gt=0)
    siteUrl: str | None = None

    @model_validator(mode='after')
    def validate_action(self):
        if self.action in ('merge', 'assign') and self.productId is None: raise ValueError('候选产品 ID 无效')
        if self.action == 'select_site':
            from urllib.parse import urlsplit
            try:
                parsed = urlsplit((self.siteUrl or '').strip())
                if parsed.scheme not in ('http', 'https') or not parsed.netloc: raise ValueError()
            except ValueError:
                raise ValueError('官网地址无效')
            self.siteUrl = self.siteUrl.strip()
        return self


class ScheduleCreate(BaseModel):
    category: str = Field(min_length=1)
    everyMinutes: int = Field(strict=True, ge=1, le=1440)
    enabled: bool = Field(default=True, strict=True)

    @field_validator('category')
    @classmethod
    def clean_category(cls, value):
        value = value.strip()
        if not value: raise ValueError('类别不能为空')
        return value


class ScheduleUpdate(BaseModel):
    everyMinutes: int | None = Field(default=None, strict=True, ge=1, le=1440)
    enabled: bool | None = Field(default=None, strict=True)

    @model_validator(mode='before')
    @classmethod
    def validate_changes(cls, value):
        if not isinstance(value, dict) or not any(key in value for key in ('everyMinutes', 'enabled')):
            raise ValueError('至少提供一个设置项')
        if any(key in value and value[key] is None for key in ('everyMinutes', 'enabled')):
            raise ValueError('设置项不能为 null')
        return value

def create_app(*, internal_api_token: str, company_service=None, product_service=None, settings_service=None, task_service=None, schedule_service=None, document_service=None, review_service=None, refresh_scheduler=None,
               illustration_reader=None, illustration_lookup=read_external, illustration_chat=None, illustration_rate_reader=None,
               conversation_service=None, client_credentials: ClientCredentials | None = None,
               quote_cases: QuoteCases | None = None, tenant_conversations=None,
               dividend_notices: NoticeReader | None = None, dividend_history=None, company_materials=None,
               script_service=None, delivery_view=None) -> FastAPI:
    if not internal_api_token or is_client_token(internal_api_token):
        raise ValueError("INTERNAL_API_TOKEN 必须是独立的管理端令牌")
    management = ManagementPrincipal()
    management_token = f"Bearer {internal_api_token}".encode("utf-8")

    @asynccontextmanager
    async def lifespan(app):
        sync = getattr(schedule_service, 'sync_schedulers', None)
        if sync is not None:
            try:
                await sync()
            except Exception:
                logging.getLogger(__name__).exception('定时计划初始化失败')
        yield

    app = FastAPI(lifespan=lifespan)
    mount_dividends(app, product_service, document_service, dividend_notices or PublishedNotices())
    identity_routes = APIRouter()
    business_routes = APIRouter()
    # Tenant credentials can only reach routes registered with an explicit scope.
    conversations = conversation_router(conversation_service, product_service, illustration_reader,
                                        illustration_lookup, illustration_rate_reader, tenant_conversations)
    tenant_routes = [("identity:read", identity_routes), ("insurance:calculate", business_routes)]
    if tenant_conversations is not None:
        tenant_routes.append(("insurance:calculate", conversations))
    business = InsuranceService(product_service, lookup=illustration_lookup, documents=document_service)
    if company_materials is None and all(service is not None for service in (
            company_service, product_service, document_service)):
        company_materials = CompanyMaterials(company_service, product_service, document_service, task_service,
                                             dividend_history)
    if company_materials is not None:
        mount_company_materials(business_routes, company_materials)
    if quote_cases is not None:
        mount_quote_cases(business_routes, quote_cases, business, illustration_reader,
                          illustration_rate_reader or illustration_reader)
    started_at = time.monotonic()

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, error: RequestValidationError):
        return JSONResponse(status_code=400, content={"code": "validation_error", "message": "请求参数无效", "details": [{"path": ".".join(str(part) for part in issue["loc"] if part not in ("body", "path", "query")), "message": issue["msg"]} for issue in error.errors()]})

    @app.exception_handler(CaseError)
    async def quote_case_error(request: Request, error: CaseError):
        return JSONResponse(status_code=error.status, content=error.payload)

    @app.exception_handler(DividendHistoryUnavailable)
    async def dividend_history_unavailable(request: Request, error: DividendHistoryUnavailable):
        return JSONResponse(status_code=503, content={'code': error.code, 'message': error.message})

    @app.exception_handler(CompanyProfileUnavailable)
    async def company_profile_unavailable(request: Request, error: CompanyProfileUnavailable):
        return JSONResponse(status_code=503, content={'code': error.code, 'message': error.message})

    @app.exception_handler(ReviewItemNotFoundError)
    async def review_not_found(request: Request, error: ReviewItemNotFoundError):
        return JSONResponse(status_code=404, content={'code': 'not_found', 'message': f'待确认项不存在：{error}'})

    @app.exception_handler(ReviewItemAlreadyResolvedError)
    async def review_resolved(request: Request, error: ReviewItemAlreadyResolvedError):
        return JSONResponse(status_code=409, content={'code': 'review_resolved', 'message': f'待确认项已处理：{error}'})

    @app.exception_handler(InvalidReviewResolutionError)
    async def invalid_resolution(request: Request, error: InvalidReviewResolutionError):
        return JSONResponse(status_code=400, content={'code': 'invalid_resolution', 'message': str(error)})

    @app.exception_handler(DocumentNotFoundError)
    async def document_not_found_handler(request: Request, error: DocumentNotFoundError):
        return JSONResponse(status_code=404, content={'code': 'not_found', 'message': f'文件不存在：{error}'})

    @app.exception_handler(DocumentOriginalIntegrityError)
    async def document_original_integrity_error(request: Request, error: DocumentOriginalIntegrityError):
        return JSONResponse(status_code=503, content={'code': 'original_integrity_error',
                                                      'message': f'留存原件未通过完整性校验：{error}'})

    @app.exception_handler(DocumentSourceNotFoundError)
    async def document_source_not_found_handler(request: Request, error: DocumentSourceNotFoundError):
        return JSONResponse(status_code=404, content={'code': 'not_found', 'message': f'文件来源不存在：{error}'})

    @app.exception_handler(LayoutStorageError)
    async def layout_storage_error(request: Request, error: LayoutStorageError):
        return JSONResponse(status_code=503, content={'code': 'layout_storage_unavailable', 'message': str(error)})

    @app.exception_handler(DuplicateScheduleError)
    async def duplicate_schedule_handler(request: Request, error: DuplicateScheduleError):
        return JSONResponse(status_code=409, content={'code': 'duplicate_schedule', 'message': f'该类别已有采集计划：{error}'})

    @app.exception_handler(ScheduleNotFoundError)
    async def schedule_not_found_handler(request: Request, error: ScheduleNotFoundError):
        return JSONResponse(status_code=404, content={'code': 'not_found', 'message': f'采集计划不存在：{error}'})

    @app.exception_handler(AssociationDisabledError)
    async def association_disabled_handler(request: Request, error: AssociationDisabledError):
        return JSONResponse(status_code=409, content={'code': 'association_crawl_disabled', 'message': '协会采集开关已关闭，不能创建新的协会索引任务'})

    @app.exception_handler(QueueUnavailableError)
    async def queue_unavailable_handler(request: Request, error: QueueUnavailableError):
        return JSONResponse(status_code=503, content={'code': 'queue_unavailable', 'message': '任务队列不可用'})

    @app.exception_handler(TaskNotControllableError)
    async def task_not_controllable_handler(request: Request, error: TaskNotControllableError):
        return JSONResponse(status_code=409, content={'code': 'task_not_controllable', 'message': str(error)})

    @app.exception_handler(TaskNotFoundError)
    async def task_not_found_handler(request: Request, error: TaskNotFoundError):
        return JSONResponse(status_code=404, content={"code": "not_found", "message": f"采集任务不存在：{error}"})

    @app.exception_handler(ProductNotFoundError)
    async def product_not_found_handler(request: Request, error: ProductNotFoundError):
        return JSONResponse(status_code=404, content={"code": "not_found", "message": f"产品不存在：{error}"})

    @app.exception_handler(CompanyNotFoundError)
    async def company_not_found_handler(request: Request, error: CompanyNotFoundError):
        return JSONResponse(status_code=404, content={"code": "not_found", "message": f"公司不存在：{error}"})

    @app.exception_handler(DuplicateCompanyError)
    async def duplicate_company_handler(request: Request, error: DuplicateCompanyError):
        return JSONResponse(status_code=409, content={"code": "duplicate_company", "message": f"公司名称已存在：{error}"})

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.method == "GET" and request.url.path == "/health":
            return await call_next(request)

        authorization = request.headers.get("authorization", "")
        principal: Principal | None = None
        if compare_digest(authorization.encode("utf-8"), management_token):
            principal = management
        elif client_credentials is not None and authorization.startswith("Bearer "):
            principal = await asyncio.to_thread(client_credentials.resolve, authorization.removeprefix("Bearer "))
        if principal is None:
            return JSONResponse(
                status_code=401,
                content={"code": "unauthorized", "message": "缺少或无效的访问凭证"},
                headers={"WWW-Authenticate": "Bearer"},
            )

        if isinstance(principal, TenantPrincipal):
            if _IDENTITY_QUERY.intersection(request.query_params) or _IDENTITY_HEADERS.intersection(request.headers):
                return JSONResponse(status_code=403, content={"code": "forbidden", "message": "请求不能指定调用者身份"})
            if not any(
                scope in principal.scopes and any(route.matches(request.scope)[0] is Match.FULL for route in router.routes)
                for scope, router in tenant_routes
            ):
                return JSONResponse(status_code=403, content={"code": "forbidden", "message": "当前凭证无权访问此接口"})
        request.state.principal = principal
        return await call_next(request)

    @identity_routes.get("/api/insurance/identity")
    def read_identity(principal: AuthenticatedPrincipal) -> Principal:
        return principal

    if script_service is not None:
        from .script_routes import mount_script_routes
        mount_script_routes(business_routes, script_service)

    if refresh_scheduler is not None:
        @app.post('/api/index-refresh/check')
        async def check_index_refresh():
            return await refresh_scheduler.check()

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "service": "baoxian-api",
            "version": "0.1.0",
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }

    @app.get("/api/system")
    async def system():
        return {
            "service": "baoxian-api",
            "version": "0.1.0",
            "python": platform.python_version(),
            "uptimeSeconds": round(time.monotonic() - started_at),
        }

    @app.get("/api/categories")
    async def categories():
        return {"source": "association", "items": [{"code": code, "name": name} for code, name in ASSOCIATION_CATEGORIES.items()]}

    if company_service is not None:
        @business_routes.get('/api/insurance/companies/{company_id}/dividends/series', response_model=DividendHistory)
        def get_insurance_series_dividend_history(
            principal: AuthenticatedPrincipal,
            company_id: Annotated[int, Path(gt=0)],
            series_name: Annotated[str, Query(min_length=1, max_length=255)],
            report_year: DividendReportYear | None = None,
            snapshot_id: Annotated[int | None, Query(gt=0)] = None,
        ):
            return series_dividends(dividend_history, company_service, company_id, series_name, report_year, snapshot_id)

        @business_routes.get('/api/insurance/companies/{company_id}/dividends/summary', response_model=DividendSummary)
        def get_insurance_company_dividend_summary(
            principal: AuthenticatedPrincipal,
            company_id: Annotated[int, Path(gt=0)],
            report_year: DividendReportYear,
        ):
            return company_dividend_summary(dividend_history, company_service, company_id, report_year)

        @app.get("/api/companies")
        def list_companies():
            return {"items": company_service.list()}

        @app.post("/api/companies", status_code=201)
        def create_company(data: CompanyInput):
            return company_service.create(data.model_dump(exclude_unset=True))

        @app.patch("/api/companies/{company_id}")
        def update_company(data: CompanyInput, company_id: int = Path(gt=0)):
            return company_service.update(company_id, data.model_dump(exclude_unset=True))

    if illustration_reader is not None:
        async def product_snapshot(product_id, reader):
            if product_service is not None:
                await asyncio.to_thread(product_service.get, product_id)
            return await reader(product_id)

        @app.post('/api/products/{product_id}/illustration/chat')
        async def product_illustration_chat(data: ChatInput, product_id: int = Path(gt=0)):
            if illustration_chat is None:
                return JSONResponse(status_code=503, content={'message': 'Hermes 演示对话未配置'})
            rules = await product_snapshot(product_id, illustration_reader)
            return await asyncio.to_thread(illustration_chat, product_id, rules, data, illustration_lookup)

        @business_routes.post('/api/products/{product_id}/illustration')
        async def product_illustration(data: Conditions, principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            rules = await product_snapshot(product_id, illustration_reader)
            return illustration(product_id, rules, data, illustration_lookup)

        @business_routes.post('/api/products/{product_id}/illustration/premium')
        async def product_premium(data: RateConditions, principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            rules = await product_snapshot(product_id, illustration_rate_reader or illustration_reader)
            _, output = await asyncio.to_thread(business.calculate, product_id, calculate_premium, data, snapshot=rules)
            return output

        @business_routes.post('/api/products/{product_id}/illustration/years')
        async def product_illustration_years(data: YearsInput, principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            rules = await product_snapshot(product_id, illustration_reader)
            _, output = await asyncio.to_thread(business.calculate, product_id, query_years, data, snapshot=rules)
            return output

        @business_routes.post('/api/products/{product_id}/illustration/full')
        async def product_illustration_full(data: Conditions, principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            rules = await product_snapshot(product_id, illustration_reader)
            _, output = await asyncio.to_thread(business.calculate, product_id, full_illustration, data, snapshot=rules)
            return output

        @business_routes.get('/api/products/{product_id}/illustration/benefits/schema', response_model=BenefitRequirements)
        async def product_benefit_requirements(
            principal: AuthenticatedPrincipal,
            product_id: int = Path(gt=0),
            group_keys: Annotated[list[BenefitGroupKey] | None, Query(min_length=1, max_length=30)] = None,
        ):
            snapshot = await product_snapshot(product_id, illustration_reader)
            return await asyncio.to_thread(business.benefit_requirements, product_id, snapshot, group_keys)

        @business_routes.post('/api/products/{product_id}/illustration/benefits', response_model=BenefitResult)
        async def product_benefits(data: BenefitInput, principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            snapshot = await product_snapshot(product_id, illustration_reader)
            return await asyncio.to_thread(business.calculate_benefits, product_id, snapshot, data)

    if product_service is not None:
        @business_routes.get('/api/insurance/products/{product_id}/dividends/history', response_model=DividendHistory)
        async def get_insurance_product_dividend_history(
            principal: AuthenticatedPrincipal,
            product_id: Annotated[int, Path(gt=0)],
            report_year: DividendReportYear | None = None,
            snapshot_id: Annotated[int | None, Query(gt=0)] = None,
        ):
            result = await asyncio.to_thread(product_dividends, dividend_history, product_service,
                                             product_id, report_year, snapshot_id)
            return await add_edition_formula_evidence(result, illustration_reader)

        @business_routes.get('/api/insurance/products')
        def search_insurance_products(
            principal: AuthenticatedPrincipal,
            query: Annotated[str, Query(min_length=1, max_length=255)],
            limit: Annotated[int, Query(ge=1, le=200)] = 10,
            offset: Annotated[int | None, Query(ge=0)] = None,
            company_id: Annotated[int | None, Query(gt=0)] = None,
            status: Literal['on_sale', 'off_sale', 'disabled', 'stopped', 'unknown'] | None = None,
        ):
            try:
                items = business.search_products(query.strip(), limit=limit, offset=offset,
                                                 company_id=company_id, status=status)
            except InvalidProductQuery as exc:
                return JSONResponse(status_code=400, content={'code': 'validation_error', 'message': str(exc)})
            return {'items': items}

        @business_routes.get('/api/insurance/products/distribution', response_model=ProductDistribution)
        def get_insurance_product_distribution(
            principal: AuthenticatedPrincipal,
            company_id: Annotated[int, Query(gt=0)],
            sales_status: DistributionSalesStatus | None = None,
        ):
            return business.product_distribution(company_id, sales_status=sales_status, reviews=review_service)

        @business_routes.get('/api/insurance/products/{product_id}')
        def get_insurance_product(principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            row = business.get_product(product_id)
            return dict(product_identity(row), company_id=row.get('companyId'),
                        category=row.get('categoryName'), integration_status=row.get('integrationStatus'))

        @business_routes.get('/api/insurance/products/{product_id}/materials')
        def diagnose_product_materials(principal: AuthenticatedPrincipal, product_id: int = Path(gt=0)):
            return business.diagnose_product_materials(product_id)

        @business_routes.post('/api/insurance/products/{product_id}/materials/read')
        async def read_product_document(data: ProductDocumentRead, principal: AuthenticatedPrincipal,
                                        product_id: int = Path(gt=0)):
            if document_service is None:
                return JSONResponse(status_code=503, content={
                    'code': 'document_storage_unavailable', 'message': '资料服务未配置。',
                })
            result = await business.read_product_document(product_id, data)
            if 'error' in result:
                status = {
                    'document_outside_product': 404, 'document_unavailable': 404,
                    'document_storage_unavailable': 503, 'document_not_ready': 409,
                }.get(result['code'], 400)
                return JSONResponse(status_code=status, content=result)
            return result

        def describe(rows):
            if delivery_view is None:
                return {}
            try:
                return {'deliverySummary': delivery_view(rows)}
            except Exception:
                # An offline local catalog must not prevent access to the development database.
                return {'deliverySummary': {'error': '演示目录或发布存储暂不可读，请核对服务与版本'}}

        @app.get("/api/products")
        def list_products(
            companyId: int | None = Query(default=None, gt=0),
            status: Literal['on_sale', 'off_sale', 'disabled', 'stopped', 'unknown'] | None = None,
            q: str | None = Query(default=None, max_length=255),
            integrationStatus: Literal['not_started', 'running', 'completed', 'partial_failed', 'failed', 'not_found'] | None = None,
            limit: int | None = Query(default=None, ge=1, le=200),
            offset: int | None = Query(default=None, ge=0),
            materialType: Literal['clause', 'rate_table', 'cash_value_table', 'prospectus'] | None = None,
            materialStatus: Literal['not_run', 'not_found', 'downloaded', 'search_failed', 'download_failed', 'attribution_pending'] | None = None,
        ):
            rows = product_service.list(company_id=companyId, status=status, q=q, integration_status=integrationStatus, limit=limit, offset=offset, material_type=materialType, material_status=materialStatus)
            return {'items': rows, **describe(rows)}

        @app.patch("/api/products/{product_id}")
        def correct_product(data: ProductCorrection, product_id: int = Path(gt=0)):
            return product_service.update_correction(product_id, data.model_dump(exclude_unset=True))

        @app.get("/api/products/{product_id}")
        def get_product(product_id: int = Path(gt=0)):
            row = product_service.get(product_id)
            describe([row])
            return row

    if review_service is not None:
        @app.post('/api/review-items/{item_id}/resolve')
        def resolve_review(data: ReviewResolution, item_id: int = Path(gt=0)):
            return review_service.resolve(item_id, data.model_dump(exclude_unset=True))

        @app.get('/api/review-items')
        def review_items(status: Literal['pending', 'resolved', 'dismissed'] | None = None, type: Literal['product_identity', 'document_attribution', 'sales_status_diff', 'correction_diff', 'source_value_diff', 'company_site'] | None = None):
            return {'items': review_service.list(status, type)}

    if document_service is not None:
        @app.get('/api/products/{product_id}/parsed-layouts')
        async def list_product_layouts(product_id: int = Path(gt=0)):
            return {'items': await document_service.list_saved_layouts(product_id)}

        @app.post('/api/products/{product_id}/parsed-layouts')
        async def parse_product_layouts(product_id: int = Path(gt=0)):
            return {'items': await document_service.parse_product_documents(product_id)}

        @app.get('/api/documents/{document_id}/saved-layout')
        async def saved_document_layout(document_id: int = Path(gt=0)):
            try:
                body = await document_service.get_saved_layout(document_id)
            except SavedLayoutNotFoundError:
                return JSONResponse(status_code=404, content={'code': 'layout_not_found', 'message': '该资料尚无已保存的解析结果'})
            return Response(body, media_type='application/json', headers={'Cache-Control': 'no-store'})

        @app.post('/api/documents/{document_id}/saved-layout')
        async def parse_document_layout(document_id: int = Path(gt=0), force: bool = False):
            try:
                body = await document_service.parse_document(document_id, force)
            except UnsupportedLayoutDocumentError:
                return JSONResponse(status_code=415, content={'code': 'unsupported_document', 'message': '仅支持四类产品资料 PDF'})
            except (NumericLayoutError, TextLayoutError) as error:
                return JSONResponse(status_code=422, content={
                    'code': 'layout_failed', 'message': 'PDF 解析失败', 'reason': str(error),
                })
            return Response(body, media_type='application/json')

        @app.get('/api/reports/p2')
        async def report_p2(companyId: int | None = Query(default=None, gt=0), productId: int | None = Query(default=None, gt=0)):
            return await document_service.p2_report(companyId, productId)

        @app.get('/api/reports/failures')
        async def report_failures(taskId: int | None = Query(default=None, gt=0), companyId: int | None = Query(default=None, gt=0), productId: int | None = Query(default=None, gt=0), limit: int = Query(default=100, ge=1, le=500)):
            return {'items': await document_service.list_failures(taskId, companyId, productId, limit)}

        @app.get('/api/documents/{document_id}/file')
        async def document_file(document_id: int = Path(gt=0)):
            file = await document_service.get_file(document_id)
            filename = quote(file['filename'], safe='._-')
            return Response(file['body'], media_type=file['contentType'], headers={'Content-Disposition': f'inline; filename="{filename}"'})

        @app.get('/api/documents/{document_id}/sources')
        async def document_sources(document_id: int = Path(gt=0)):
            return {'items': await document_service.list_sources(document_id)}

        @app.get('/api/documents/{document_id}/layout')
        async def document_layout(document_id: int = Path(gt=0)):
            try:
                return await document_service.get_numeric_layout(document_id)
            except UnsupportedNumericDocumentError:
                return JSONResponse(status_code=415, content={
                    'code': 'unsupported_numeric_document', 'message': '仅支持费率表和现金价值表 PDF',
                })
            except NumericLayoutError as error:
                return JSONResponse(status_code=422, content={
                    'code': 'numeric_layout_failed', 'message': '表格 PDF 解析失败', 'reason': str(error),
                })

        @app.get('/api/documents/{document_id}/parsed-content')
        async def document_parsed_content(document_id: int = Path(gt=0)):
            try:
                return await document_service.get_parsed_content(document_id, prefer_saved=True)
            except UnsupportedTextDocumentError:
                return JSONResponse(status_code=415, content={
                    'code': 'unsupported_text_document', 'message': '仅支持产品条款和说明书 PDF',
                })
            except TextLayoutError as error:
                return JSONResponse(status_code=422, content={
                    'code': 'text_layout_failed', 'message': '正文 PDF 解析失败', 'reason': str(error),
                })

        @app.get('/api/crawl-tasks/{task_id}/document-snapshots')
        async def document_snapshots(task_id: int = Path(gt=0)):
            return {'items': await document_service.list_task_snapshots(task_id)}

        @app.get('/api/document-sources/{source_id}/snapshot')
        async def document_snapshot(source_id: int = Path(gt=0)):
            return HTMLResponse(await document_service.get_snapshot(source_id))

    if schedule_service is not None:
        @app.get('/api/schedules')
        async def list_schedules():
            return {'items': await schedule_service.list()}

        @app.post('/api/schedules', status_code=201)
        async def create_schedule(data: ScheduleCreate):
            names = ('人寿保险', '年金保险', '健康保险', '意外伤害保险', '委托管理业务')
            categories = {f'PubNewProdTypeCode_{index:02d}': name for index, name in enumerate(names)}
            if data.category not in categories:
                return JSONResponse(status_code=400, content={'code': 'unknown_category', 'message': f'未知的协会类别：{data.category}'})
            return await schedule_service.create({'code': data.category, 'name': categories[data.category]}, data.everyMinutes, data.enabled)

        @app.patch('/api/schedules/{schedule_id}')
        async def update_schedule(data: ScheduleUpdate, schedule_id: int = Path(gt=0)):
            return await schedule_service.update(schedule_id, data.model_dump(exclude_unset=True))

    if settings_service is not None:
        @app.get("/api/settings/runtime")
        def get_settings():
            return settings_service.get()

        @app.put("/api/settings/runtime")
        def update_settings(data: SettingsUpdate):
            return settings_service.update(data.model_dump(exclude_unset=True))

    if task_service is not None:
        @app.get('/api/index-overview')
        def index_overview():
            if product_service is None:
                return JSONResponse(status_code=503, content={'message': '产品服务不可用'})
            progress = {row['categoryCode']: row for row in task_service.index_progress()}
            tasks = task_service.list(task_type='association_index')
            counts = product_service.count_by_category()
            names = ('人寿保险', '年金保险', '健康保险', '意外伤害保险', '委托管理业务')
            items = []
            for index, name in enumerate(names):
                code = f'PubNewProdTypeCode_{index:02d}'
                state = progress.get(code)
                category_tasks = [task for task in tasks if task['scope']['category']['code'] == code]
                latest_total = next((task['reportedTotal'] for task in category_tasks if task['reportedTotal'] is not None), None)
                completed = [task['finishedAt'] for task in category_tasks if task['status'] == 'completed' and task['finishedAt']]
                status = 'running' if any(task['status'] == 'running' for task in category_tasks) else 'queued' if any(task['status'] == 'queued' for task in category_tasks) else 'completed' if state and state['completedAt'] else 'incomplete' if state and state['nextPage'] > 1 else 'not_started'
                next_page = state['nextPage'] if state else 1
                latest = category_tasks[0] if category_tasks else None
                items.append({'code': code, 'name': name, 'status': status, 'productCount': counts.get(code, 0), 'cycle': state['cycle'] if state else 1, 'nextPage': next_page, 'completedPages': next_page if state and state['completedAt'] else max(0, next_page - 1) if state else 0, 'completedAt': state['completedAt'] if state else None, 'updatedAt': state['updatedAt'] if state else None, 'latestCompletedAt': max(completed) if completed else None, 'reportedTotal': latest_total, 'latestTask': {'id': latest['id'], 'status': latest['status']} if latest else None})
            return {'items': items}

        @app.get('/api/reports/coverage')
        def coverage_report():
            return {'items': task_service.coverage()}

        async def create_company_document_task(company_id, product_ids=None, shortcut=False):
            if company_service is None or product_service is None:
                return JSONResponse(status_code=503, content={'code': 'company_service_unavailable', 'message': '公司资料服务不可用'})
            companies = await asyncio.to_thread(company_service.list)
            company = next((row for row in companies if row['id'] == company_id), None)
            if company is None:
                return JSONResponse(status_code=404, content={'code': 'not_found', 'message': f'公司不存在：{company_id}'})
            if not company.get('officialSiteUrl'):
                return JSONResponse(status_code=400, content={'code': 'company_site_missing', 'message': '公司未配置官网，不能发起资料任务' if shortcut else '公司未配置官网'})
            products = await asyncio.to_thread(product_service.list, company_id=company_id)
            if product_ids is not None:
                selected_ids = set(product_ids)
                products = [product for product in products if product['id'] in selected_ids]
                if len(products) != len(selected_ids):
                    return JSONResponse(status_code=400, content={'code': 'unknown_product', 'message': '产品选择包含不属于该公司的产品'})
            return await task_service.create_company_task(company, products)

        @app.post('/api/companies/{company_id}/document-tasks', status_code=202)
        async def create_company_document_shortcut(company_id: int = Path(gt=0)):
            return await create_company_document_task(company_id, shortcut=True)

        @app.post('/api/crawl-tasks', status_code=202)
        async def create_task(data: Annotated[IndexTaskInput | CompanyDocumentsTaskInput | CompanySiteDiscoveryInput, Field(discriminator='type')]):
            if isinstance(data, CompanyDocumentsTaskInput):
                return await create_company_document_task(data.companyId, data.productIds)
            if isinstance(data, CompanySiteDiscoveryInput):
                if company_service is None:
                    return JSONResponse(status_code=503, content={'code': 'company_service_unavailable', 'message': '公司服务不可用'})
                companies = await asyncio.to_thread(company_service.list)
                if data.companyIds is not None:
                    selected_ids = set(data.companyIds)
                    selected = [company for company in companies if company['id'] in selected_ids]
                    if len(selected) != len(selected_ids):
                        return JSONResponse(status_code=400, content={'code': 'unknown_company', 'message': '公司选择包含不存在的公司'})
                    if any(company.get('officialSiteUrl') for company in selected):
                        return JSONResponse(status_code=400, content={'code': 'company_site_exists', 'message': '公司已配置官网，不覆盖现有值'})
                else:
                    selected = [company for company in companies if not company.get('officialSiteUrl')]
                if not selected:
                    return JSONResponse(status_code=400, content={'code': 'no_company_to_discover', 'message': '没有需要发现官网的公司'})
                return await task_service.create_company_site_discovery_task(selected)
            names = ('人寿保险', '年金保险', '健康保险', '意外伤害保险', '委托管理业务')
            categories = {f'PubNewProdTypeCode_{index:02d}': name for index, name in enumerate(names)}
            if data.category not in categories:
                return JSONResponse(status_code=400, content={'code': 'unknown_category', 'message': f'未知的协会类别：{data.category}'})
            return await task_service.create_index_task({'code': data.category, 'name': categories[data.category]}, data.maxPages, data.saleAfter)

        @app.get("/api/crawl-tasks")
        def list_tasks(
            status: Literal['queued', 'running', 'completed', 'partial_failed', 'failed', 'cancelled'] | None = None,
            type: Literal['association_index', 'company_documents', 'company_site_discovery', 'company_upstream'] | None = None,
            companyId: int | None = Query(default=None, gt=0), productId: int | None = Query(default=None, gt=0),
            limit: int | None = Query(default=None, ge=1, le=100), offset: int = Query(default=0, ge=0),
        ):
            items = task_service.list(status=status, task_type=type)
            if companyId is not None:
                items = [task for task in items if (task['scope'].get('company') or {}).get('id') == companyId or any(company.get('id') == companyId for company in task['scope'].get('companies', []))]
            if productId is not None:
                items = [task for task in items if any(product.get('id') == productId for product in task['scope'].get('products', []))]
            total = len(items)
            page = items[offset:offset + limit] if limit else items[offset:]
            return {'items': page, 'total': total, 'hasMore': offset + len(page) < total}

        @app.post("/api/crawl-tasks/{task_id}/retry-failed")
        async def retry_failed_task(task_id: int = Path(gt=0)):
            return await task_service.retry_failed(task_id)

        @app.post("/api/crawl-tasks/{task_id}/resume")
        async def resume_task(task_id: int = Path(gt=0)):
            return await task_service.resume(task_id)

        @app.post("/api/crawl-tasks/{task_id}/retry")
        async def retry_task(task_id: int = Path(gt=0)):
            return await task_service.retry(task_id)

        @app.post("/api/crawl-tasks/{task_id}/cancel")
        def cancel_task(task_id: int = Path(gt=0)):
            return task_service.cancel(task_id)

        @app.get("/api/crawl-tasks/{task_id}/events")
        async def task_events(task_id: int = Path(gt=0)):
            initial = await asyncio.to_thread(task_service.get, task_id)
            terminal = {'completed', 'failed', 'partial_failed', 'cancelled'}

            def event(name, data):
                return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"

            async def stream():
                detail = initial
                last_payload = json.dumps(detail, ensure_ascii=False, sort_keys=True)
                yield event('task', detail)
                while detail['status'] not in terminal:
                    await asyncio.sleep(1)
                    try:
                        detail = await asyncio.to_thread(task_service.get, task_id)
                    except Exception:
                        return
                    payload = json.dumps(detail, ensure_ascii=False, sort_keys=True)
                    if payload != last_payload:
                        last_payload = payload
                        yield event('task', detail)
                yield event('done', {'status': detail['status']})

            return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'})

        @app.get("/api/crawl-tasks/{task_id}")
        def get_task(task_id: int = Path(gt=0)):
            task = task_service.get(task_id)
            if task['type'] == 'company_site_discovery' and company_service is not None:
                companies = {company['id']: company for company in company_service.list()}
                units = {unit['unitKey']: unit for unit in task['units']}
                task['companySites'] = []
                for company in task['scope'].get('companies', []):
                    unit = units.get(f"company-site:{company['id']}", {})
                    task['companySites'].append({'companyId': company['id'], 'companyName': company['name'], 'currentSiteUrl': companies.get(company['id'], {}).get('officialSiteUrl'), 'state': unit.get('state', 'pending'), 'reason': unit.get('lastError')})
            elif task['type'] == 'association_index' and product_service is not None:
                ids = set(task_service.list_task_products(task_id))
                products = product_service.list() if ids else []
                task['products'] = [{'id': product['id'], 'name': product['confirmedName'] if product['confirmedName'] is not None else product['name'], 'companyName': product['companyName'], 'salesStatus': product['confirmedSalesStatus'] if product['confirmedSalesStatus'] is not None else product['salesStatus']} for product in products if product['id'] in ids]
            return task

    for router in (identity_routes, business_routes, conversations):
        app.include_router(router)
    return app
