"""Local stdio adapters for the insurance business and optional assistant HTTP APIs."""

import argparse
import asyncio
from inspect import signature
from ipaddress import ip_address
import json
import os
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .client_credentials import is_client_token
from .company_lookup import COMPANIES_PATH, CompanyLookupQuery, CompanyLookupResult
from .company_materials import CompanyMaterialsQuery, CompanyMaterialsResult, MATERIALS_PATH
from .script_routes import SCRIPTS_SEARCH_PATH, ScriptProductCategory, ScriptScenario, ScriptSearchResult
from .benefits import BenefitInput, BenefitResult, Key as BenefitGroupKey
from .benefit_requirements import BenefitRequirements
from .conversation_materials import ProductDocumentRead
from .dividend.queries import DividendHistory, DividendSummary, validate_report_year
from .identity import TenantPrincipal
from .illustration import Conditions, RateConditions
from .illustration_tools import Year, YearMetric, YearsInput, YEAR_METRICS
from .product_distribution import DistributionSalesStatus, ProductDistribution
from .quote_cases import Calculation, CaseList, CaseRevision, RequestId, Revision, SavedResult


_Handle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
_Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
_ProductId = Annotated[int, Field(strict=True, gt=0)]
_Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
_ExactName = Annotated[str, StringConstraints(min_length=1, max_length=255)]
_ReportYear = Annotated[int, Field(strict=True, ge=1000, le=9999), AfterValidator(validate_report_year)]
_SalesStatus = Literal['on_sale', 'off_sale', 'disabled', 'stopped', 'unknown']
_READ_ONLY = ToolAnnotations(readOnlyHint=True)
_CASE_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


class ProductIdentity(BaseModel):
    product_id: int
    name: str
    company: str | None
    filing_number: str | None
    sales_status: str | None


class ProductSearchResult(BaseModel):
    items: list[ProductIdentity]


class ProductDetail(ProductIdentity):
    company_id: int | None
    category: str | None
    integration_status: str | None


class DocumentReference(BaseModel):
    document_id: int
    type: str
    version_status: str
    snapshot_id: int | None
    source_url: str | None
    download_url: str | None
    fetched_at: str | None
    file_url: str
    snapshot_url: str | None


class MaterialDiagnosis(BaseModel):
    product_id: int
    name: str
    company: str | None
    integration_status: str | None
    association_records: list[dict]
    materials: list[dict]
    current_documents: list[DocumentReference]
    historical_documents: list[DocumentReference]


class DocumentContent(BaseModel):
    product_id: int
    document: DocumentReference
    document_version_id: str
    source_sha256: str
    layout_sha256: str | None
    page_count: int
    parse_status: str
    page: dict | None = None
    section: dict | None = None
    sections: list[dict] | None = None
    chunks: list[dict] | None = None
    next_offset: int | None
    code: Literal['section_ambiguous', 'section_not_found'] | None = None


class CrawlReceipt(BaseModel):
    task_id: int
    status: str
    type: str
    company_id: int
    product_ids: list[int]
    read_count: int | None
    unit_counts: dict[str, int]
    failed_units: list[dict]
    reason: str | None = None


class CalculationResult(BaseModel):
    product_id: int
    conditions: RateConditions
    status: str
    missing: list[str]


class PremiumResult(CalculationResult):
    annual_premium: str | None
    single_premium: str | None = None
    basic_amount: str | None
    total_premium: str | None
    issue: str | None
    rate_conversion: dict | None


class YearsResult(CalculationResult):
    conditions: Conditions
    years: list[int]
    metrics: list[YearMetric]
    rows: list[dict[str, int | str | None]]
    calculation: dict
    issue: str | None = None
    table_keys: list | None = None
    exit: dict | None = None


class IllustrationResult(CalculationResult):
    conditions: Conditions
    display: Literal['full']
    annual_premium: str | None
    single_premium: str | None = None
    basic_amount: str | None
    assumptions: list
    rows: list[dict[str, int | str | None]]
    issue: str | None = None
    table_keys: list | None = None
    cash_value_source: dict | None = None
    exit: dict | None = None


def _loopback_origin(value: str, setting: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
        if (url.scheme in {'http', 'https'} and not url.userinfo and url.path == '/'
                and not url.query and not url.fragment and ip_address(url.host).is_loopback):
            return url
    except (ValueError, httpx.InvalidURL):
        pass
    raise ValueError(f'{setting} must be a loopback origin, e.g. http://127.0.0.1:3001')


def _result(payload: dict, *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type='text', text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
        isError=error,
    )


def _error(code: str, message: str, **details) -> CallToolResult:
    return _result(dict(code=code, message=message, **details), error=True)


async def _forward(
    api: httpx.AsyncClient, method: str, path: str, *, output: type[BaseModel] | None = None, **kwargs,
) -> CallToolResult:
    try:
        response = await api.request(method, path, **kwargs)
    except httpx.TimeoutException:
        return _error('service_timeout', '本机保险服务响应超时。')
    except httpx.RequestError:
        return _error('service_unreachable', '无法连接本机保险服务。')

    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or response.is_redirect:
        return _error('invalid_service_response', '本机保险服务返回了无法读取的响应。',
                      http_status=response.status_code)
    if output is not None and response.is_success:
        try:
            output.model_validate(payload)
        except ValidationError:
            return _error('invalid_service_response', '本机保险服务返回的数据不符合工具契约。',
                          http_status=response.status_code)
    return _result(payload, error=not response.is_success)


class BusinessMCP(FastMCP):
    """Publish success schemas while passing HTTP error objects through as MCP errors."""

    def __init__(self):
        self.outputs: dict[str, type[BaseModel]] = {}
        self.arguments: dict[str, set[str]] = {}
        super().__init__('Insurance Business', log_level='WARNING', instructions=(
            '用产品 ID 读取资料或独立试算。金额为十进制字符串，缺项保留为 null 并附状态。'
            '现价显示一位小数，完整演示从第 1 保单年度起，源表第 0 年可单独查询。'
        ))

    def business_tool(self, output: type[BaseModel], *, annotations: ToolAnnotations = _READ_ONLY):
        def register(fn):
            self.outputs[fn.__name__] = output
            self.arguments[fn.__name__] = set(signature(fn).parameters)
            return self.tool(annotations=annotations)(fn)
        return register

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = dict(tool.inputSchema, additionalProperties=False)
            tool.outputSchema = self.outputs[tool.name].model_json_schema()
        return tools

    async def call_tool(self, name: str, arguments: dict):
        # FastMCP permits additional top-level arguments by default.
        if name in self.arguments and arguments.keys() - self.arguments[name]:
            return _error('validation_error', '请求包含未声明的参数。')
        try:
            return await super().call_tool(name, arguments)
        except ToolError as error:
            if not isinstance(error.__cause__, ValidationError):
                raise
            return _error('validation_error', '请求参数无效。')


def build_assistant_server(api: httpx.AsyncClient) -> FastMCP:
    server = FastMCP('Insurance Assistant', log_level='WARNING', instructions=(
        '使用网页或本工具返回的 conversation_id 续接会话。为每个新输入生成 request_id。'
        '响应丢失时保留原输入和请求 ID 重试。可先读回会话历史。'
        '按所问展示数值，并保留 answer 中与结果有关的条件、计算基数和换算步骤。'
        '现金价值显示一位小数。完整逐年表从保单年度 1 开始，源表第 0 年现价可单独显示。'
    ))

    @server.tool()
    async def insurance_chat(
        request_id: _Handle,
        message: _Message,
        conversation_id: _Handle | None = None,
        product_id: _ProductId | None = None,
        case_id: UUID | None = None,
        revision: Revision | None = None,
    ) -> CallToolResult:
        """提交保险对话回合。省略会话 ID 开始新会话，传入已有 ID 续接。每个新输入使用新的请求 ID。
        answer 是保险助手的答复，包含该问题所需的计算过程。result 是本轮试算数据。用户明确要求完整演示时，result.display 为 full。
        """
        return await _forward(api, 'POST', '/api/insurance/chat', json={
            'request_id': request_id, 'message': message,
            'conversation_id': conversation_id, 'product_id': product_id,
            'case_id': str(case_id) if case_id is not None else None, 'revision': revision,
        })

    @server.tool(annotations=_READ_ONLY)
    async def list_insurance_conversations(
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> CallToolResult:
        """按最近更新时间列出本机用户的保险会话，支持分页。"""
        return await _forward(api, 'GET', '/api/insurance/conversations', params={'limit': limit, 'offset': offset})

    @server.tool(annotations=_READ_ONLY)
    async def read_insurance_conversation(conversation_id: _Handle) -> CallToolResult:
        """读取指定保险会话的全部回合、试算、证据和失败状态。"""
        if conversation_id in {'.', '..'} or '/' in conversation_id or '\\' in conversation_id:
            return _error('validation_error', '会话 ID 必须是单一标识。')
        return await _forward(api, 'GET', '/api/insurance/conversations/' + quote(conversation_id, safe=''))

    return server


class CompanyMaterialsToolResult(BaseModel):
    """Accepts both full CompanyMaterialsResult and compact paginated detail projections."""
    model_config = ConfigDict(extra='allow')
    company: dict[str, Any]
    coverage: dict[str, Any] | list[dict[str, Any]] | None = None
    product_archive: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None
    citations: list[dict[str, Any]] | None = None
    page: dict[str, Any] | None = None
    full_result_url: str | None = None


def build_server(api: httpx.AsyncClient, *, crawl_enabled: bool = False) -> FastMCP:
    server = BusinessMCP()

    async def project(kind, product_id, explicit, case_id, revision, **case_options):
        if case_id is None and revision is None and product_id is not None and explicit is not None and not case_options:
            return await _forward(api, 'POST', f'/api/products/{product_id}/illustration/{kind}',
                                  json=explicit.model_dump(mode='json'))
        if case_id is not None and revision is not None and product_id is None and explicit is None:
            return await _forward(api, 'POST', '/api/insurance/case-calculations', json={
                'case_id': str(case_id), 'revision': revision, 'calculation': dict(kind=kind, **case_options),
            })
        return _error('validation_error', '请提供完整的产品与计算参数，或完整的方案 ID 与版本。')

    @server.business_tool(TenantPrincipal)
    async def get_insurance_identity() -> CallToolResult:
        """读取当前客户端凭证绑定的租户、主体、客户端及权限。"""
        return await _forward(api, 'GET', '/api/insurance/identity')

    @server.business_tool(ProductSearchResult)
    async def search_insurance_products(
        query: _Query,
        limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 10,
        offset: Annotated[int, Field(strict=True, ge=0)] | None = None,
        company_id: _ProductId | None = None,
        status: _SalesStatus | None = None,
    ) -> CallToolResult:
        """按名称关键字查公开产品，可按公司及销售状态筛选和分页。返回产品 ID、公司、备案号及销售状态。"""
        params = dict(query=query, limit=limit, offset=offset, company_id=company_id, status=status)
        return await _forward(api, 'GET', '/api/insurance/products',
                              params={key: value for key, value in params.items() if value is not None})

    @server.business_tool(ProductDetail)
    async def get_insurance_product(product_id: _ProductId) -> CallToolResult:
        """读取指定产品的确认名称、备案、分类、销售与资料接入状态。"""
        return await _forward(api, 'GET', f'/api/insurance/products/{product_id}')

    @server.business_tool(ProductDistribution)
    async def get_insurance_product_distribution(
        company_id: _ProductId,
        sales_status: DistributionSalesStatus | None = None,
    ) -> CallToolResult:
        """读取指定法人的本地已入库产品险种与销售状态分布，以及每格的产品明细。"""
        params = {'company_id': company_id}
        if sales_status is not None:
            params['sales_status'] = sales_status
        return await _forward(api, 'GET', '/api/insurance/products/distribution', params=params)

    @server.business_tool(CompanyLookupResult)
    async def find_insurance_companies(query: CompanyLookupQuery | None = None) -> CallToolResult:
        """按法人全名、简称、曾用名或外部编码查本地候选。code 保留前导零，默认监管法人码。
        as_of 用于判断事实时点；历史观测可定位候选。多法人命中时保留各自 ID 与依据。
        """
        params = query.model_dump(mode='json', exclude_none=True) if query is not None else None
        return await _forward(api, 'GET', COMPANIES_PATH, params=params, output=CompanyLookupResult)

    @server.business_tool(CompanyMaterialsToolResult)
    async def get_insurance_company_materials(
        company_id: _ProductId,
        query: CompanyMaterialsQuery | None = None,
        detail: Literal['current_solvency', 'solvency_history', 'coverage'] | None = None,
        offset: Annotated[int, Field(strict=True, ge=0)] = 0,
    ) -> CallToolResult:
        """按法人读取留存资料、产品版本、披露、原件引用及覆盖缺口。按产品、红利系列/年度/快照或偿付季度筛选。
        红利官网产品全名传 official_product_name，官网系列名传 series_name，本地产品版本传 product_id。
        读取 official_product_match 以区分名称匹配、同名候选和未匹配，并查看留存快照及本地归属。
        query.view=dossier 同时读取主档、股东、机构历史、季报和年度红利统计。as_of 限定主档时点，
        institution_key 限定机构沿革，start_period/end_period 限定季度，start_year/end_year 限定红利统计年度，
        product_id 限定产品版本。
        可选传 detail（current_solvency / solvency_history / coverage）与 offset 返回 8000 字预算内的轻量投影与分页，
        避免大体积偿付档案被截断。
        传入 receipt_id 可查看同一法人的限定补采回执。原件链接需要保险客户端凭证。
        """
        params = query.model_dump(mode='json', exclude_none=True) if query is not None else {}
        if detail is not None:
            params['detail'] = detail
        if offset:
            params['offset'] = offset
        output_model = None if (detail is not None or offset) else CompanyMaterialsResult
        return await _forward(api, 'GET', MATERIALS_PATH.format(company_id=company_id),
                              params=params or None, output=output_model)

    @server.business_tool(ScriptSearchResult)
    async def search_insurance_scripts(
        query: _Query,
        scenario: ScriptScenario | None = None,
        product_category: ScriptProductCategory | None = None,
        top_k: Annotated[int, Field(strict=True, ge=1, le=5)] = 3,
    ) -> CallToolResult:
        """按标准保险业务关键词检索中国内地个人人身险、健康险与储蓄险已发布话术、回答骨架及合规红线。
        调用前请遵守：
        1. 适用边界：闲聊、纯数值算费/查表，以及非内地个人人身险品类（如车险、宠物险、香港/境外保单、家财险、雇主险、航延/旅游险、运费险、碎屏险、公众/货运责任险等）请直接跳过，不要调用。
        2. Query 重写：不要原样透传用户口语长句，先去除生活叙事干扰词，提炼为 3~8 个空格分隔的标准保险业务关键词（如“保险公司 倒闭 偿付能力 资金安全”）。
        3. 参数建议：默认不传 scenario（保持全局检索）以避免跨场景误过滤，仅在明确限定单一场景时再传入。
        话术仅作表达结构与沟通口径参考，不得覆盖业务工具实际返回的保费、现价、给付、红利或偿付数值。
        """
        body = {'query': query, 'top_k': top_k}
        if scenario is not None:
            body['scenario'] = scenario
        if product_category is not None:
            body['product_category'] = product_category
        return await _forward(api, 'POST', SCRIPTS_SEARCH_PATH, json=body, output=ScriptSearchResult)

    @server.business_tool(MaterialDiagnosis)
    async def diagnose_product_materials(product_id: _ProductId) -> CallToolResult:
        """读取产品资料状态、披露与获取记录、当前及历史原件引用。"""
        return await _forward(api, 'GET', f'/api/insurance/products/{product_id}/materials')

    @server.business_tool(DividendHistory)
    async def get_insurance_product_dividend_history(
        product_id: _ProductId, report_year: _ReportYear | None = None, snapshot_id: _ProductId | None = None,
    ) -> CallToolResult:
        """读取本版及同系列旧版公开红利。previous_editions 是旧版参考，结合公式证据说明给付差异。"""
        params = {key: value for key, value in dict(report_year=report_year, snapshot_id=snapshot_id).items()
                  if value is not None}
        return await _forward(api, 'GET', f'/api/insurance/products/{product_id}/dividends/history', params=params)

    @server.business_tool(DividendHistory)
    async def get_insurance_series_dividend_history(
        company_id: _ProductId, series_name: _ExactName,
        report_year: _ReportYear | None = None, snapshot_id: _ProductId | None = None,
    ) -> CallToolResult:
        """按公司和精确官网系列名读取公开的系列历史红利实现率、成员原文及定位。"""
        params = {key: value for key, value in dict(series_name=series_name, report_year=report_year,
                                                    snapshot_id=snapshot_id).items() if value is not None}
        return await _forward(api, 'GET', f'/api/insurance/companies/{company_id}/dividends/series', params=params)

    @server.business_tool(DividendSummary)
    async def get_insurance_company_dividend_summary(company_id: _ProductId, report_year: _ReportYear) -> CallToolResult:
        """按报告年度汇总已保存的公司公开红利快照，分列口径、有效样本数、均值及证据。"""
        return await _forward(api, 'GET', f'/api/insurance/companies/{company_id}/dividends/summary',
                              params={'report_year': report_year})

    @server.business_tool(DocumentContent)
    async def read_product_document(product_id: _ProductId, request: ProductDocumentRead) -> CallToolResult:
        """读取归属产品的条款或说明书 PDF。按物理页码、章节及 offset 读正文和原页引文；省略页和章节列出目录。
        返回解析状态、原件摘要与版本。复用已保存且校验通过的布局；缓存未命中按需解析，结果随响应返回。
        """
        return await _forward(api, 'POST', f'/api/insurance/products/{product_id}/materials/read',
                              json=request.model_dump(mode='json'))

    @server.business_tool(PremiumResult)
    async def calculate_insurance_premium(
        product_id: _ProductId | None = None, conditions: RateConditions | None = None,
        case_id: UUID | None = None, revision: Revision | None = None,
    ) -> CallToolResult:
        """换算保费、总保费和基本保额。传产品 ID 和投保条件，或传方案 ID 和指定版本。"""
        return await project('premium', product_id, conditions, case_id, revision)

    @server.business_tool(YearsResult)
    async def query_insurance_years(
        product_id: _ProductId | None = None, query: YearsInput | None = None,
        case_id: UUID | None = None, revision: Revision | None = None,
        years: Annotated[list[Year], Field(min_length=1, max_length=131)] | None = None,
        metrics: Annotated[list[YearMetric], Field(min_length=1, max_length=len(YEAR_METRICS))] | None = None,
    ) -> CallToolResult:
        """按产品 ID 和 query 查询年度，或传方案 ID、版本、years 和可选 metrics。趸交可传 payment_mode=single、coverage_years 和 single_premium 或 basic_amount。"""
        options = {key: value for key, value in dict(years=years, metrics=metrics).items() if value is not None}
        return await project('years', product_id, query, case_id, revision, **options)

    @server.business_tool(IllustrationResult)
    async def insurance_illustration(
        product_id: _ProductId | None = None, conditions: Conditions | None = None,
        case_id: UUID | None = None, revision: Revision | None = None,
    ) -> CallToolResult:
        """按产品 ID 与条件或方案 ID 与版本，返回完整逐年演示、适用的给付和演示假设。"""
        return await project('full', product_id, conditions, case_id, revision)

    @server.business_tool(BenefitRequirements)
    async def get_insurance_benefit_requirements(
        product_id: _ProductId,
        group_keys: Annotated[list[BenefitGroupKey], Field(min_length=1, max_length=30)] | None = None,
    ) -> CallToolResult:
        """读取已绑定责任组、分支及结算所需事实、可用正常假设、引用的责任和年末估值来源。可限定责任组。"""
        return await _forward(api, 'GET', f'/api/products/{product_id}/illustration/benefits/schema',
                              params={'group_keys': group_keys} if group_keys is not None else None,
                              output=BenefitRequirements)

    @server.business_tool(BenefitResult)
    async def calculate_insurance_benefits(product_id: _ProductId, request: BenefitInput) -> CallToolResult:
        """按责任组试算合同给付。默认采用正常情景并返回实际使用的假设；mode=strict 仅使用输入事实。金额用十进制字符串，日期用 YYYY-MM-DD。"""
        return await _forward(api, 'POST', f'/api/products/{product_id}/illustration/benefits',
                              json=request.model_dump(mode='json', exclude_unset=True))

    @server.business_tool(CaseRevision, annotations=_CASE_WRITE)
    async def create_insurance_case(product_id: _ProductId, conditions: Conditions,
                                    request_id: RequestId) -> CallToolResult:
        """保存一份新试算方案，返回方案 ID 和初始版本。响应丢失时用相同请求 ID 和参数重试。"""
        return await _forward(api, 'POST', '/api/insurance/cases', json=dict(
            product_id=product_id, conditions=conditions.model_dump(mode='json'), request_id=request_id,
        ))

    @server.business_tool(CaseList)
    async def list_insurance_cases(
        limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
        offset: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] = 0,
    ) -> CallToolResult:
        """列出当前主体的试算方案及各自的最新版本。"""
        return await _forward(api, 'GET', '/api/insurance/cases', params=dict(limit=limit, offset=offset))

    @server.business_tool(CaseRevision)
    async def read_insurance_case(case_id: UUID, revision: Revision | None = None) -> CallToolResult:
        """读取方案的指定版本。省略版本时读取当前版本。"""
        return await _forward(api, 'GET', f'/api/insurance/cases/{case_id}',
                              params={} if revision is None else {'revision': revision})

    @server.business_tool(CaseRevision, annotations=_CASE_WRITE)
    async def update_insurance_case(case_id: UUID, expected_revision: Revision, product_id: _ProductId,
                                    conditions: Conditions, request_id: RequestId) -> CallToolResult:
        """按预期版本提交完整产品和条件，生成新版本。未提供的条件清空。旧版本冲突时返回当前版本号。"""
        return await _forward(api, 'PUT', f'/api/insurance/cases/{case_id}', json=dict(
            expected_revision=expected_revision, product_id=product_id,
            conditions=conditions.model_dump(mode='json'), request_id=request_id,
        ))

    @server.business_tool(SavedResult, annotations=_CASE_WRITE)
    async def save_insurance_result(case_id: UUID, revision: Revision, calculation: Calculation,
                                    request_id: RequestId) -> CallToolResult:
        """按指定版本由服务端计算并保存回执，返回结果 ID、输入、数据版本和结果。"""
        return await _forward(api, 'POST', '/api/insurance/results', json=dict(
            case_id=str(case_id), revision=revision,
            calculation=calculation.model_dump(mode='json'), request_id=request_id,
        ))

    @server.business_tool(SavedResult)
    async def read_insurance_result(result_id: UUID) -> CallToolResult:
        """读取已保存的结果、输入条件及版本。"""
        return await _forward(api, 'GET', f'/api/insurance/results/{result_id}')

    if crawl_enabled:
        @server.business_tool(CrawlReceipt, annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True,
        ))
        async def submit_company_document_task(
            product_ids: Annotated[list[_ProductId], Field(min_length=1)], request_id: RequestId,
        ) -> CallToolResult:
            """为指定产品提交官网资料采集任务。同一请求号重试沿用原任务。"""
            return await _forward(api, 'POST', '/api/insurance/crawl-tasks',
                                  json=dict(product_ids=product_ids, request_id=request_id))

        @server.business_tool(CrawlReceipt)
        async def get_crawl_task(task_id: _ProductId) -> CallToolResult:
            """读取当前主体采集任务的状态、处理数量及失败原因。"""
            return await _forward(api, 'GET', f'/api/insurance/crawl-tasks/{task_id}')

    return server


async def _run(origin: httpx.URL, token: str, *, assistant: bool) -> None:
    async with httpx.AsyncClient(
        base_url=origin,
        headers={'Authorization': f'Bearer {token}'},
        timeout=httpx.Timeout(300.0, connect=5.0),
        trust_env=False,
        follow_redirects=False,
    ) as api:
        if assistant:
            server = build_assistant_server(api)
        else:
            server = build_server(api, crawl_enabled=os.environ.get('INSURANCE_CRAWL_ENABLED') == '1')
        await server.run_stdio_async()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--assistant',
        action='store_true',
        help='[DEPRECATED] serve the legacy local assistant entry; use the unified business MCP + isolated Hermes instead',
    )
    args = parser.parse_args()
    try:
        if args.assistant:
            import sys
            print(
                'DeprecationWarning: insurance_mcp --assistant is deprecated and scheduled for removal after isolated pure-MCP Hermes cutover.',
                file=sys.stderr,
            )
            setting = 'INSURANCE_ASSISTANT_MCP_BASE_URL'
            origin = _loopback_origin(os.environ.get(setting, ''), setting)
            assistant_client = os.environ.get('INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN')
            if assistant_client is not None:
                token = assistant_client
                if not is_client_token(token):
                    raise ValueError('INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN must be an issued client credential')
            else:
                token = os.environ.get('INTERNAL_API_TOKEN', '')
                if not token or is_client_token(token) or any(not 33 <= ord(character) <= 126 for character in token):
                    raise ValueError('INTERNAL_API_TOKEN must be set to the local assistant API token')
        else:
            setting = 'INSURANCE_MCP_BASE_URL'
            origin = _loopback_origin(os.environ.get(setting, 'http://127.0.0.1:3001'), setting)
            token = os.environ.get('INSURANCE_MCP_CLIENT_TOKEN', '')
            if not is_client_token(token):
                raise ValueError('INSURANCE_MCP_CLIENT_TOKEN must be set to an issued client credential')
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    asyncio.run(_run(origin, token, assistant=args.assistant))


if __name__ == '__main__':
    main()
