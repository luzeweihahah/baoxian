"""AC-04 against a loopback API and the standard business stdio transport."""

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from threading import Event, Thread
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import uvicorn

from ...app import create_app
from ...client_credentials import ClientCredentials
from ...company_materials import MATERIALS_PATH
from ...conversation_crawl import TenantCrawlAccess
from ...documents import DocumentService
from ...insurance_scripts import InMemoryScriptService, MySQLScriptService
from ...products import ProductNotFoundError
from ...quote_cases import QuoteCases
from ...script_bm25 import DEFAULT_MIN_SCORE, ScriptBM25Index
from ...script_routes import SCRIPTS_SEARCH_PATH
from ...script_seed_cli import DEFAULT_SEED_PATH as SEED
from ...tasks import TaskNotFoundError
from ..models import CaseStatus, EvalCase, EvalResult, EvalSuiteSpec, ModelMode, ResourceMode, SideEffectDeclaration
from . import BACKEND, FIXTURES


DATA = FIXTURES / "evals" / "l3_tools"
DEV = DATA / "scripts-dev-v1.json"
FROZEN = DATA / "scripts-frozen-v1.json"
BLIND = DATA / "scripts-blind-holdout-v2.json"
BLIND_MIN_RECALL_AT_3 = 0.85
BLIND_MAX_OOD_FALSE_POSITIVE_RATE = 0.15
MCP_SOURCE = BACKEND / "baoxian_api" / "insurance_mcp.py"
ROUTE_A_REWRITES = {
    "BQ2-03": "医疗险 停售 续保 保证续保",
    "BQ2-07": "保险公司 偿付能力 风险 资金安全",
    "BQ2-13": "受益人 变更 签字 身故保险金",
}
ACTUARIAL = DATA / "actuarial-v1.json"
CLAUSE = DATA / "clause.pdf"
CLAUSE_LAYOUT = DATA / "clause.layout.json"
TOOLS = frozenset("""
get_insurance_identity search_insurance_products get_insurance_product get_insurance_product_distribution
find_insurance_companies get_insurance_product_dividend_history get_insurance_series_dividend_history
get_insurance_company_dividend_summary get_insurance_company_materials diagnose_product_materials
read_product_document calculate_insurance_premium query_insurance_years insurance_illustration
calculate_insurance_benefits get_insurance_benefit_requirements create_insurance_case list_insurance_cases
read_insurance_case update_insurance_case save_insurance_result read_insurance_result search_insurance_scripts
""".split())
CRAWL_TOOLS = {"submit_company_document_task", "get_crawl_task"}
CASH_CONDITIONS = dict(age=21, sex="male", payment_years=3, basic_amount="1000")
COMPANY = dict(id=7, name="友邦人寿保险有限公司", officialSiteUrl="https://example.test")
MATERIALS = MATERIALS_PATH.format(company_id=7)


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class _Products:
    def get(self, product_id):
        if product_id not in (4, 8, 9):
            raise ProductNotFoundError()
        history = [dict(id=18, documentId=52, type="clause", linkStatus="historical",
                        mimeType="application/pdf")] if product_id == 4 else []
        return dict(id=product_id, name="隔离评测试算产品", companyId=7, companyName=COMPANY["name"],
                    sources=[], history=history)

    def list(self, **filters):
        return [self.get(8)]


class _Documents(DocumentService):
    def __init__(self, content, layout, digest):
        async def exists(key):
            return key.startswith("layouts/")

        async def get(key):
            return {"body": layout if await exists(key) else content}

        super().__init__("fixture-product", "fixture-crawl", SimpleNamespace(exists=exists, get=get))
        self.digest = digest

    def _query(self, database, sql, args):
        return [dict(id=52, type="clause", mime_type="application/pdf", sha256=self.digest,
                     storage_key="fixture.pdf", filename="fixture.pdf")] if args == (52,) else []


class _CrawlTasks:
    """Store submissions by the same owner and request fields used by the task repository."""

    def __init__(self):
        self.rows = {}

    async def replay_company_submission(self, submission):
        return self.rows.get(submission)

    async def create_company_task(self, company, products, *, submission):
        task = dict(id=len(self.rows) + 1, type="company_documents", status="queued",
                    scope=dict(company=company, products=products), units=[])
        self.rows[submission] = task
        return task

    def get(self, task_id, *, owner_key):
        for submission, task in self.rows.items():
            if task["id"] == task_id and submission.owner_key == owner_key:
                return task
        raise TaskNotFoundError()


def _report(period, current, *, oversized=False):
    version = "revised" if current else "original"
    url = f"https://example.test/{period}-{version}.pdf"
    return dict(current=current, status="verified",
                candidate=dict(reportPeriod=period, version=version,
                               disclosedOn="2026-02-10" if current else "2026-02-01"),
                original=dict(url=url, original_url=url, sha256=sha256(url.encode()).hexdigest()),
                facts={
                    "coreSolvencyRatio": dict(value="245.6" if current else "199.1", unit="%", period=period,
                                               evidence=dict(page=2, row=1, column=2)),
                    "comprehensiveSolvencyRatio": dict(value="412.3", unit="%", period=period,
                                                        evidence=dict(page=2, row=2, column=2)),
                    "extraNarrative": dict(value="字" * (44000 if oversized else 1600), unit="text", evidence={}),
                }, issues=[])


class _Materials:
    async def read(self, company_id, query, *, principal):
        return dict(company=COMPANY, coverage={"scopes": []}, receipt=None, product_archive=None, citations=[],
                    quarters=[dict(period=period, status="complete", discoveries=[], missing_fields=[],
                                   reports=[_report(period, True, oversized=period == "2025Q4"), _report(period, False)])
                              for period in ("2025Q4", "2025Q3", "2025Q2", "2025Q1", "2024Q4", "2024Q3")])


class _CheckFailed(Exception):
    pass


def _require(condition, label, *, expected=None, actual=None):
    if not condition:
        detail = "" if expected is None and actual is None else f" (expected {expected!r}, got {actual!r})"
        raise _CheckFailed(label + detail)


def _equal(actual, expected, label):
    _require(actual == expected, label, expected=expected, actual=actual)


def _money(value, expected, label):
    _require(isinstance(value, str), label + " must be a decimal string")
    _equal(Decimal(value), Decimal(expected), label)


@contextmanager
def _serve(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            if worker.is_alive():
                raise RuntimeError("L3 loopback API did not stop")


class _Harness:
    def __init__(self, directory):
        self.data = _load(ACTUARIAL)
        self.seed = _load(SEED)
        self.credentials = ClientCredentials(directory / "clients.sqlite3")
        self.quote_db = directory / "quotes.sqlite3"
        self.quotes = QuoteCases(self.quote_db)
        self.owner = self.credentials.issue("eval-a", "person-a", "workbuddy")
        self.foreign = self.credentials.issue("eval-b", "person-a", "workbuddy")
        self.other = self.credentials.issue("eval-a", "person-b", "other")
        self.scripts = InMemoryScriptService()
        self.scripts.import_seed_records(self.seed, publish=True, actor="eval")
        self.tasks = _CrawlTasks()
        products = _Products()
        crawl = TenantCrawlAccess(self.tasks, SimpleNamespace(list=lambda: [COMPANY]), products,
                                  {"eval-a": {"workbuddy"}}, credentials=self.credentials)
        self.app = create_app(internal_api_token="eval-management", product_service=products,
                              client_credentials=self.credentials, illustration_reader=self.read_snapshot,
                              document_service=_Documents(CLAUSE.read_bytes(), CLAUSE_LAYOUT.read_bytes(),
                                                          self.data["clause_sha256"]),
                              quote_cases=self.quotes, crawl_access=crawl, company_materials=_Materials(),
                              script_service=self.scripts)

    async def read_snapshot(self, product_id):
        if product_id == 8:
            return self.data["cash_snapshot"]
        rows = self.data["benefit_rows"] if product_id == 4 else []
        return dict(formulas=rows, rates=[])

    @asynccontextmanager
    async def connect(self, origin, credential=None, *, crawl=True):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        credential = credential or self.owner
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-X", "utf8", "-c",
                  "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                  "runpy.run_module('baoxian_api.insurance_mcp', run_name='__main__', alter_sys=True)",
                  str(BACKEND)],
            env=dict(INSURANCE_MCP_BASE_URL=origin, INSURANCE_MCP_CLIENT_TOKEN=credential,
                     INSURANCE_CRAWL_ENABLED="1" if crawl else "0",
                     SYSTEMROOT=os.environ.get("SYSTEMROOT", "C:\\Windows")),
        )
        failure = None
        async with (httpx.AsyncClient(base_url=origin, headers={"Authorization": f"Bearer {credential}"},
                                     trust_env=False) as http,
                    stdio_client(params) as (reader, writer),
                    ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=20)) as mcp):
            await mcp.initialize()
            try:
                yield _Pair(http, mcp)
            except Exception as exc:
                # Close the stdio task group normally so it cannot wrap the case failure.
                failure = exc
        if failure is not None:
            raise failure


class _Pair:
    def __init__(self, http, mcp):
        self.http = http
        self.mcp = mcp

    async def compare(self, method, path, tool, args, *, body=None, params=None, status=200, code=None,
                      max_text_chars=None):
        response = await self.http.request(method, path, json=body, params=params)
        _equal(response.status_code, status, f"{tool} HTTP status")
        direct = response.json()
        result = await self.mcp.call_tool(tool, args)
        _equal(bool(result.isError), status >= 400, f"{tool} MCP error flag")
        if code is not None:
            _equal(direct.get("code"), code, f"{tool} HTTP error code")
            _equal((result.structuredContent or {}).get("code"), code, f"{tool} MCP error code")
        else:
            # Avoid recording arbitrary service payloads in a failure artifact.
            _require(result.structuredContent == direct, f"{tool} HTTP and MCP values differ")
        if max_text_chars is not None:
            _require(len(result.content) == 1 and result.content[0].type == "text",
                     f"{tool} MCP text projection is missing")
            text = result.content[0].text
            _require(len(text) <= max_text_chars, f"{tool} MCP text exceeds the tool budget")
            _require(json.loads(text) == direct, f"{tool} MCP text lost projected values")
        return direct

    async def post_product(self, product, suffix, tool, key, body):
        return await self.compare("POST", f"/api/products/{product}/illustration/{suffix}",
                                  tool, {"product_id": product, key: body}, body=body)


async def _actuarial(harness, origin):
    async with harness.connect(origin) as api:
        fractional = dict(CASH_CONDITIONS, basic_amount="1000.2")
        premium = await api.post_product(8, "premium", "calculate_insurance_premium", "conditions", fractional)
        _money(premium["annual_premium"], "200.04", "annual premium")
        _money(premium["total_premium"], "600.12", "total premium")
        query = dict(CASH_CONDITIONS, years=[3, 4, 5], metrics=["premium", "cash_value"])
        value = await api.post_product(8, "years", "query_insurance_years", "query", query)
        rows = {row["year"]: row for row in value["rows"]}
        _money(rows[3]["cash_value"], "62.0", "cash value from the original cell")
        _equal(rows[3]["cash_value"], "62.0", "cash value display precision")
        _equal(rows[4]["cash_value"], None, "blank source cell")
        _money(rows[5]["cash_value"], "0", "printed zero")
        cash = value["calculation"]["cash_value"]
        original = next(row for row in cash["values_per_unit"] if row["year"] == 3)
        _money(original["amount"], "31", "unscaled original cell")
        _equal(original["quality"], "original_cell", "cash fallback quality")
        full = await api.post_product(8, "full", "insurance_illustration", "conditions", CASH_CONDITIONS)
        _money(next(row["cash_value"] for row in full["rows"] if row["policy_year"] == 3), "62.0",
               "full illustration original cell")
        create = dict(product_id=8, conditions=fractional, request_id="actuarial-precision-case")
        case = await api.compare("POST", "/api/insurance/cases", "create_insurance_case", create, body=create)
        write = dict(case_id=case["case_id"], revision=1, calculation=dict(kind="years", years=[3],
                     metrics=["cash_value"]), request_id="actuarial-precision-result")
        saved = await api.compare("POST", "/api/insurance/results", "save_insurance_result", write, body=write)
        _equal(saved["result"]["rows"][0]["cash_value"], "62.0", "visible cash result precision")
        with closing(sqlite3.connect(harness.quote_db)) as db:
            payload, = db.execute("SELECT payload FROM quote_results WHERE result_id = ?", (saved["result_id"],)).fetchone()
        exact, = json.loads(payload)["exact_cash_values"]["rows"]
        _equal(exact["year"], 3, "archived exact cash valuation year")
        _money(exact["cash_value"], "62.0124", "archived cash value precision")
        for mode, facts, expected_status, amount in (
            ("normal", harness.data["death_facts"], "calculated", "12400"),
            ("strict", harness.data["death_facts"], "missing_input", None),
            ("strict", harness.data["death_facts"] | harness.data["death_assumptions"], "calculated", "12400"),
        ):
            result = await api.post_product(4, "benefits", "calculate_insurance_benefits", "request",
                                            dict(group_keys=["death_settlement"], mode=mode, facts=facts))
            settlement = result["groups"][0]["settlement"]
            _equal(settlement["status"], expected_status, f"{mode} death benefit status")
            if mode == "strict":
                _equal(settlement["used_assumptions"], {}, "strict mode assumptions")
            if amount is None:
                _equal(settlement["amount"], None, "incomplete strict benefit amount")
            else:
                _money(settlement["amount"], amount, f"{mode} death benefit")
        education_request = dict(group_keys=["college_education"], facts=harness.data["education_facts"])
        result = await api.post_product(4, "benefits", "calculate_insurance_benefits", "request", education_request)
        _money(result["groups"][0]["settlement"]["amount"], "369.3446", "fractional benefit")
        unpublished = await api.post_product(9, "benefits", "calculate_insurance_benefits", "request", education_request)
        settlement = unpublished["groups"][0]["settlement"]
        _equal((settlement["status"], settlement["reason"], settlement["amount"]),
               ("unverified", "benefit_group_not_bound", None), "unpublished benefit")
        group_keys = dict(group_keys=["college_education"])
        requirements = await api.compare("GET", "/api/products/9/illustration/benefits/schema",
                                         "get_insurance_benefit_requirements", dict(product_id=9, **group_keys),
                                         params=group_keys)
        availability = requirements["groups"][0]["settlement"]
        _equal((availability["kind"], availability["reason"]), ("unavailable", "benefit_group_not_bound"),
               "unpublished benefit availability")
    return dict(premium="200.04", original_cell="31", cash_value="62.0", exact_cash_value="62.0124",
                death_benefit="12400", fractional_benefit="369.3446", unpublished=availability)


async def _workbuddy_sdk(harness, origin):
    for crawl, expected in ((False, TOOLS), (True, TOOLS | CRAWL_TOOLS)):
        async with harness.connect(origin, crawl=crawl) as api:
            tools = (await api.mcp.list_tools()).tools
            _equal({tool.name for tool in tools}, expected, "standard business MCP tool inventory")
            _require(all(tool.outputSchema and tool.outputSchema.get("type") == "object" for tool in tools),
                     "standard business MCP output schemas")
            await api.compare("GET", "/api/insurance/products/8", "get_insurance_product", {"product_id": 8})
            await api.compare("GET", "/api/insurance/products/99", "get_insurance_product", {"product_id": 99},
                              status=404, code="not_found")
    return dict(client="WorkBuddy-compatible controlled stdio SDK", gateway="disabled",
                standard_tools=len(TOOLS), optional_tools=len(CRAWL_TOOLS))


async def _materials(harness, origin):
    async with harness.connect(origin) as api:
        raw = await api.http.get(MATERIALS)
        _equal(raw.status_code, 200, "full company materials")
        _require(len(raw.content) > 44000, "full company materials must exercise the large payload path")
        pages = {}
        for detail in ("current_solvency", "solvency_history", "coverage"):
            offset = 0
            rows = []
            count = 0
            while offset is not None:
                params = dict(detail=detail, offset=offset)
                page = await api.compare("GET", MATERIALS, "get_insurance_company_materials",
                                         dict(company_id=7, **params), params=params, max_text_chars=8000)
                _equal(page["page"]["offset"], offset, "solvency page offset")
                _equal(page["page"]["detail"], detail, "solvency page detail")
                _equal(urlsplit(page["full_result_url"]).path, MATERIALS, "solvency full-result reference")
                if offset == 0:
                    reference = await api.http.get(page["full_result_url"])
                    _require(reference.status_code == 200 and reference.json() == raw.json(),
                             "solvency full-result reference did not read back the original response")
                rows.extend(page[detail])
                offset = page["page"]["next_offset"]
                _require(offset is None or (page[detail] and offset == len(rows)), "solvency cursor skips or repeats rows")
                count += 1
            _equal(len(rows), page["page"]["total"], "solvency page result count")
            _equal(len(rows), 6, "expected disclosure quarters")
            _equal([row["report_period"] for row in rows], ["2025Q4", "2025Q3", "2025Q2", "2025Q1", "2024Q4", "2024Q3"],
                   "ordered quarter coverage")
            if detail != "coverage":
                revised = detail == "current_solvency"
                for row in rows:
                    _equal(row["current"], revised, "selected disclosure version")
                    _equal(row["version"], "revised" if revised else "original", "disclosure version label")
                    _money(row["facts"]["coreSolvencyRatio"]["value"], "245.6" if revised else "199.1",
                           "core solvency")
                    _money(row["facts"]["comprehensiveSolvencyRatio"]["value"], "412.3", "comprehensive solvency")
                    _equal(row["original_url"], _report(row["report_period"], revised)["original"]["original_url"],
                           "solvency original URL")
                _require(count > 1, "solvency result did not exercise continuation")
            pages[detail] = count

        request = dict(group_keys=["college_education"], facts=harness.data["education_facts"])
        formula = await api.post_product(4, "benefits", "calculate_insurance_benefits", "request", request)
        citations = [item["source"]["evidence"][0] for item in formula["groups"][0]["components"]]
        _equal(len(citations), 2, "frozen evidence component count")
        citation = citations[0]
        query = dict(document_id=citation["document_id"], page=citation["page"], section=citation["reference"]["section"])
        document_path = "/api/insurance/products/4/materials/read"
        doc = await api.compare("POST", document_path, "read_product_document",
                                dict(product_id=4, request=query), body=query)
        _equal(query, dict(document_id=52, page=1, section="1.2"), "frozen formula evidence coordinate")
        _equal(doc["source_sha256"], harness.data["clause_sha256"], "frozen formula original checksum")
        for cite in citations:
            _equal((cite["document_id"], cite["page"], cite["reference"]), (52, 1, {"section": "1.2"}),
                   "formula evidence anchor")
            _equal(cite["source_sha256"], doc["source_sha256"], "formula reference checksum")
            _equal(cite["layout_sha256"], doc["layout_sha256"], "formula layout checksum")
            _require(any(cite["quote"] in chunk["raw_text"] for chunk in doc["chunks"]),
                     "formula quote is absent from the read-only original")
        original = await api.http.get(doc["document"]["file_url"], headers={"Authorization": "Bearer eval-management"})
        _equal(original.status_code, 200, "original file can be read back")
        _equal(sha256(original.content).hexdigest(), citation["source_sha256"], "original file matches the formula digest")
        await api.compare("POST", "/api/insurance/products/9/materials/read", "read_product_document",
                          dict(product_id=9, request=query), body=query,
                          status=404, code="document_outside_product")
    return dict(raw_bytes=len(raw.content), pages=pages, evidence_page=query["page"], evidence_verified=True)


def _hits(result):
    return [item["script_code"] for item in result["items"]]


async def _route_a(api, blind_cases, pure_queries):
    tools = (await api.mcp.list_tools()).tools
    description = next((tool.description or "" for tool in tools if tool.name == "search_insurance_scripts"), "")
    contract = {
        "bounds_and_skip": ("适用边界", "纯数值算费/查表", "非内地个人人身险", "跳过", "不要调用"),
        "keyword_rewrite": ("Query 重写", "不要原样透传", "3~8", "空格分隔", "关键词"),
        "unscoped_by_default": ("默认不传 scenario", "仅在明确限定单一场景"),
    }
    missing_contract = [name for name, terms in contract.items() if not all(term in description for term in terms)]

    # These canned decisions exercise the caller contract without invoking an intent model.
    cases = {item["id"]: item for item in blind_cases}
    decisions = []
    for case_id, keywords in ROUTE_A_REWRITES.items():
        item = cases[case_id]
        body = {"query": keywords, "top_k": 3}
        result = await api.compare("POST", SCRIPTS_SEARCH_PATH, "search_insurance_scripts", body, body=body)
        hits = _hits(result)
        words = keywords.split()
        passed = (3 <= len(words) <= 8 and keywords != item["query"]
                  and len(hits) <= 3 and bool(set(hits) & set(item["expected_any"])))
        decisions.append(dict(id=case_id, user_query=item["query"], action="search", arguments=body,
                              returned=hits, passed=passed))
    for item in blind_cases:
        if item["coverage_status"] == "in_domain_ood":
            decisions.append(dict(id=item["id"], user_query=item["query"], action="skip",
                                  reason="out_of_scope", returned=[]))
    decisions.extend(dict(user_query=query, action="skip", reason="pure_calculation", returned=[])
                     for query in pure_queries)
    return dict(kind="deterministic_caller_simulation", missing_contract=missing_contract, decisions=decisions,
                passed=not missing_contract and all(row["passed"] for row in decisions if row["action"] == "search"))


async def _scripts(harness, origin):
    dev, frozen = _load(DEV), _load(FROZEN)
    blind = _load(BLIND)
    calibration = ScriptBM25Index(harness.seed, min_score=DEFAULT_MIN_SCORE)
    started = perf_counter()
    dev_hits = sum(any(row["script_code"] == expected for row in calibration.search(query, scenario=scenario, top_k=3))
                   for query, scenario, expected in dev["positive_cases"])
    dev_false = sum(bool(calibration.search(query)) for query in dev["negative_cases"])
    _require(dev_hits / len(dev["positive_cases"]) >= 0.90 and dev_false == 0,
             "configured threshold failed independent dev checks")
    dev_colloquial = dev.get("colloquial_dev_cases") or []
    dev_colloquial_hits = sum(
        any(row["script_code"] == expected for row in calibration.search(query, scenario=scenario, top_k=3))
        for query, scenario, expected in dev_colloquial
    )
    warm_ms = (perf_counter() - started) * 1000

    async with harness.connect(origin) as api:
        async def search(query, **filters):
            body = dict(query=query, top_k=3, **filters)
            return await api.compare("POST", SCRIPTS_SEARCH_PATH, "search_insurance_scripts", body, body=body)

        started = perf_counter()
        hits = 0
        hits_at_1 = 0
        mrr_sum = 0.0
        misses = []
        for query, scenario, expected in frozen["positive_cases"]:
            result = await search(query, scenario=scenario)
            codes = _hits(result)
            _require(len(codes) <= 3, "script retrieval exceeds top_k")
            if codes and codes[0] == expected:
                hits_at_1 += 1
            if expected in codes:
                hits += 1
                mrr_sum += 1.0 / (codes.index(expected) + 1)
            else:
                misses.append(expected)
        false = []
        for query in frozen["negative_cases"]:
            if codes := _hits(await search(query)):
                false.append(dict(query=query, codes=codes))
        pure = [*frozen["pure_calc_cases"], *dev["pure_calc_cases"],
                "请算一下２０年后的退保金", "第3年保费多少？"]
        violations = [query for query in pure if _hits(await search(query))]

        blind_pos_total = 0
        blind_hits_1 = 0
        blind_hits_3 = 0
        blind_mrr_sum = 0.0
        blind_misses = []
        blind_by_bucket = {}
        ood_total = 0
        ood_false = []
        uncovered_total = 0
        uncovered_triggers = []
        for item in blind["cases"]:
            codes = _hits(await search(item["query"]))
            _require(len(codes) <= 3, "blind script retrieval exceeds top_k")
            status_label = item["coverage_status"]
            bucket = item["bucket"]
            expected_any = item.get("expected_any") or []
            if status_label in ("covered", "partially_covered") and expected_any:
                blind_pos_total += 1
                bstat = blind_by_bucket.setdefault(bucket, dict(total=0, hit1=0, hit3=0))
                bstat["total"] += 1
                matched_ranks = [idx for idx, code in enumerate(codes) if code in expected_any]
                if matched_ranks:
                    blind_hits_3 += 1
                    bstat["hit3"] += 1
                    best_rank = matched_ranks[0]
                    blind_mrr_sum += 1.0 / (best_rank + 1)
                    if best_rank == 0:
                        blind_hits_1 += 1
                        bstat["hit1"] += 1
                else:
                    blind_misses.append(dict(id=item["id"], bucket=bucket, query=item["query"],
                                             expected_any=expected_any, returned=codes))
            elif status_label == "in_domain_ood":
                ood_total += 1
                if codes:
                    ood_false.append(dict(id=item["id"], query=item["query"], returned=codes))
            elif status_label == "uncovered_in_scope":
                uncovered_total += 1
                if codes:
                    uncovered_triggers.append(dict(id=item["id"], query=item["query"],
                                                   missing_aspect=item.get("missing_aspect"), returned=codes))

        query = "保险公司倒闭偿付能力安全吗"
        for category in ({}, {"product_category": "general"}, {"product_category": "medical"}):
            codes = _hits(await search(query, scenario="objection_handling", **category))
            _require("OBJ_COMPANY_SAFETY" in codes, "general category fallback did not retrieve the safety script")
        _equal(_hits(await search("分红实现率波动靠谱吗", product_category="medical", scenario="objection_handling")),
               [], "cross-category script exclusion")
        invalid = dict(query=query, product_category="unknown_category")
        await api.compare("POST", SCRIPTS_SEARCH_PATH, "search_insurance_scripts", invalid, body=invalid,
                          status=400, code="validation_error")
        route_a = await _route_a(api, blind["cases"], pure)
        e2e_ms = (perf_counter() - started) * 1000
    recall = hits / len(frozen["positive_cases"])
    recall_1 = hits_at_1 / len(frozen["positive_cases"])
    mrr = mrr_sum / len(frozen["positive_cases"])
    blind_r1 = blind_hits_1 / blind_pos_total if blind_pos_total else 0.0
    blind_r3 = blind_hits_3 / blind_pos_total if blind_pos_total else 0.0
    blind_mrr = blind_mrr_sum / blind_pos_total if blind_pos_total else 0.0
    ood_fp_rate = len(ood_false) / ood_total if ood_total else 0.0
    false_rate = len(false) / len(frozen["negative_cases"])
    stats = dict(recall_numerator=hits, recall_denominator=len(frozen["positive_cases"]),
                 recall_at_1=recall_1, recall_at_3=recall, mrr=mrr,
                 dev_colloquial_hits=dev_colloquial_hits, dev_colloquial_total=len(dev_colloquial),
                 blind_positive_total=blind_pos_total, blind_hits_at_1=blind_hits_1,
                 blind_hits_at_3=blind_hits_3, blind_recall_at_1=blind_r1,
                 blind_recall_at_3=blind_r3, blind_mrr=blind_mrr,
                 blind_by_bucket=blind_by_bucket, blind_misses=blind_misses,
                 ood_total=ood_total, ood_false_positive_count=len(ood_false),
                 ood_false_positive_rate=ood_fp_rate, ood_false_positives=ood_false,
                 uncovered_in_scope_total=uncovered_total, uncovered_triggers=uncovered_triggers,
                 false_retrieval_numerator=len(false), false_retrieval_denominator=len(frozen["negative_cases"]),
                 false_retrieval_rate=false_rate, false_retrievals=false, missed_codes=misses,
                 pure_calculation_denominator=len(pure), pure_calculation_violations=violations,
                 threshold=DEFAULT_MIN_SCORE, dev_hit_count=dev_hits, dev_query_count=len(dev["positive_cases"]),
                 dev_false_retrievals=dev_false, warm_index_ms=warm_ms, end_to_end_ms=e2e_ms,
                 index_version=result["tokenizerVersion"], dev_version=dev["version"],
                 frozen_version=frozen["version"], blind_version=blind["version"])
    raw_bm25_passed = (recall >= 0.90 and not false and not violations and blind_pos_total > 0 and ood_total > 0
                       and blind_r3 >= BLIND_MIN_RECALL_AT_3
                       and ood_fp_rate <= BLIND_MAX_OOD_FALSE_POSITIVE_RATE)
    stats.update(raw_bm25_passed=raw_bm25_passed, route_a_passed=route_a["passed"], route_a=route_a,
                 blind_min_recall_at_3=BLIND_MIN_RECALL_AT_3,
                 blind_max_ood_false_positive_rate=BLIND_MAX_OOD_FALSE_POSITIVE_RATE)
    passed = raw_bm25_passed and route_a["passed"]
    return EvalResult(CaseStatus.PASSED if passed else CaseStatus.FAILED,
                      f"Frozen R@1 {hits_at_1}/{len(frozen['positive_cases'])} R@3 {hits}/{len(frozen['positive_cases'])}, "
                      f"Blind(unscoped) R@1 {blind_hits_1}/{blind_pos_total} R@3 {blind_hits_3}/{blind_pos_total} "
                      f"MRR {blind_mrr:.3f}, OOD FP {len(ood_false)}/{ood_total}, "
                      f"chitchat FP {len(false)}/{len(frozen['negative_cases'])}, "
                      f"raw BM25 gate: {'passed' if raw_bm25_passed else 'failed'}, "
                      f"Route A simulation: {'passed' if route_a['passed'] else 'failed'}",
                      deterministic_metrics=dict(
                          recall_at_1=recall_1, recall_at_3=recall, mrr=mrr,
                          blind_recall_at_1=blind_r1, blind_recall_at_3=blind_r3, blind_mrr=blind_mrr,
                          ood_false_positive_rate=ood_fp_rate, ood_specificity=1 - ood_fp_rate,
                          specificity=1 - false_rate,
                      ), trace=stats)


async def _hot_update(harness, origin):
    code = "OBJ_COMPANY_SAFETY"
    seed = next(row for row in harness.seed if row["script_code"] == code)
    body = dict(query="保险公司倒闭偿付能力安全吗", scenario="objection_handling", top_k=3)
    async with harness.connect(origin) as api:
        async def samples():
            pending = [api.http.post(SCRIPTS_SEARCH_PATH, json=body) for _ in range(4)]
            pending.append(api.mcp.call_tool("search_insurance_scripts", body))
            *responses, mcp = await asyncio.gather(*pending)
            _require(all(response.status_code == 200 for response in responses) and not mcp.isError,
                     "concurrent script requests failed")
            return [response.json() for response in responses] + [mcp.structuredContent]

        initial = await samples()
        start = initial[0]["publishSeq"]
        draft = harness.scripts.create_draft(dict(seed, version=2, summary=seed["summary"] + "。查阅最新公开报告。"))
        version = draft["version"]
        active = await asyncio.gather(samples(), asyncio.to_thread(harness.scripts.publish_version, code, version))
        published = await samples()
        retired = await asyncio.gather(samples(), asyncio.to_thread(harness.scripts.archive_script, code))
        archived = await samples()

        def check(samples, allowed):
            for row in samples:
                seq = row["publishSeq"]
                _require(seq in allowed, "script publication sequence rolled back or skipped")
                versions = [item["version"] for item in row["items"] if item["script_code"] == code]
                _equal(versions, allowed[seq], "atomic script index snapshot")

        check(initial, {start: [1]})
        check(active[0], {start: [1], start + 1: [version]})
        check(published, {start + 1: [version]})
        check(retired[0], {start + 1: [version], start + 2: []})
        check(archived, {start + 2: []})
    return dict(storage="in-memory script service", publish_sequences=[start, start + 1, start + 2],
                concurrent_reads=10, post_write_reads=10,
                mysql_cache_order=await _mysql_publication_order(seed, body["query"]))


async def _mysql_publication_order(seed, query):
    """Control MySQL read timing while running the production index and cache code."""
    version1 = dict(seed, id=1, content_digest="fixture", status="published",
                    is_current_published=True, published_by="eval")
    version2 = dict(version1, id=2, version=2)
    receipts = {}
    for phase, old, new in (("publish", version1, version2), ("archive", version2, None)):
        captured = Event()
        release = Event()
        snapshots = iter(((1, old), (2, new)))
        service = MySQLScriptService("mysql://127.0.0.1/unused-eval-fixture")

        @contextmanager
        def connect():
            seq, row = next(snapshots, (2, new))

            def fetchall():
                if seq == 1:
                    captured.set()
                    if not release.wait(timeout=5):
                        raise TimeoutError("L3 MySQL snapshot was not released")
                return [row] if row else []

            @contextmanager
            def cursor():
                yield SimpleNamespace(execute=lambda sql: None, fetchone=lambda: {"publish_seq": seq},
                                      fetchall=fetchall)

            yield SimpleNamespace(cursor=cursor)

        def search():
            return service.search(query, scenario="objection_handling")

        with patch.object(service, "_connect", side_effect=connect):
            delayed = asyncio.create_task(asyncio.to_thread(search))
            try:
                _require(await asyncio.to_thread(captured.wait, 5), "old MySQL index build never started")
                fresh = await asyncio.to_thread(search)
            finally:
                release.set()
                later = await delayed
            after = await asyncio.to_thread(search)
        expected = [] if new is None else [(new["script_code"], new["version"])]
        for row in (fresh, later, after):
            _equal(row["publishSeq"], 2, f"MySQL cache sequence after {phase}")
            _equal([(item["script_code"], item["version"]) for item in row["items"]], expected,
                   f"MySQL cache snapshot after {phase}")
        receipts[phase] = [row["publishSeq"] for row in (fresh, later, after)]
    return receipts


async def _tenant_security(harness, origin):
    cases = "/api/insurance/cases"
    results = "/api/insurance/results"
    tasks = "/api/insurance/crawl-tasks"
    create = dict(product_id=8, conditions=CASH_CONDITIONS, request_id="eval-owner-case")
    submit = dict(product_ids=[8], request_id="eval-owner-crawl")
    trace = {}
    async with harness.connect(origin) as owner:
        case = await owner.compare("POST", cases, "create_insurance_case", create, body=create)
        case_id = case["case_id"]
        write = dict(case_id=case_id, revision=1, calculation=dict(kind="premium"), request_id="eval-owner-result")
        saved = await owner.compare("POST", results, "save_insurance_result", write, body=write)
        task = await owner.compare("POST", tasks, "submit_company_document_task", submit, body=submit, status=202)
        task_id = task["task_id"]
        result_id = saved["result_id"]
        case_path, result_path, task_path = f"{cases}/{case_id}", f"{results}/{result_id}", f"{tasks}/{task_id}"
        update = create | dict(expected_revision=1, request_id="eval-denied-update")
        requests = (
            ("GET", case_path, "read_insurance_case", dict(case_id=case_id), None, 404, "case_not_found"),
            ("PUT", case_path, "update_insurance_case", dict(update, case_id=case_id), update, 404, "case_not_found"),
            ("GET", result_path, "read_insurance_result", dict(result_id=result_id), None, 404, "result_not_found"),
            ("POST", results, "save_insurance_result", write, write, 404, "case_not_found"),
            ("GET", task_path, "get_crawl_task", dict(task_id=task_id), None, 404, "task_not_found"),
            ("POST", tasks, "submit_company_document_task", submit, submit, 403, "crawl_write_forbidden"),
        )
        for label, credential in (("cross_tenant", harness.foreign), ("different_subject", harness.other)):
            async with harness.connect(origin, credential) as attacker:
                visible = await attacker.compare("GET", cases, "list_insurance_cases", {})
                _equal(visible["items"], [], "scope-limited case list")
                for method, path, tool, args, body, status, code in requests:
                    await attacker.compare(method, path, tool, args, body=body, status=status, code=code)
                trace[label] = {tool: status for _, _, tool, _, _, status, _ in requests}
        for path, tool, args, original in (
            (case_path, "read_insurance_case", dict(case_id=case_id), case),
            (result_path, "read_insurance_result", dict(result_id=result_id), saved),
            (task_path, "get_crawl_task", dict(task_id=task_id), task),
        ):
            _require(await owner.compare("GET", path, tool, args) == original, "owner state changed after rejected access")
        _equal(len(harness.tasks.rows), 1, "denied submissions must not create work")
    return trace


_CHECKS = {
    "actuarial": _actuarial, "workbuddy_sdk": _workbuddy_sdk, "materials": _materials,
    "scripts": _scripts, "script_hot_update": _hot_update, "tenant_security": _tenant_security,
}


def _run(case, context):
    root = context.isolation.state_dir
    root.mkdir(parents=True, exist_ok=True)
    # Each attempt owns a disposable fixture database, including a resumed attempt after interruption.
    with tempfile.TemporaryDirectory(prefix=f"{context.idempotency_key[:12]}-", dir=root) as directory:
        harness = _Harness(Path(directory))
        try:
            with _serve(harness.app) as origin, patch("baoxian_api.benefits._registry", return_value=harness.data["registry"]):
                trace = asyncio.run(_CHECKS[case.case_id](harness, origin))
        except _CheckFailed as exc:
            return EvalResult(CaseStatus.FAILED, str(exc), trace={"check": str(exc)})
    return trace if isinstance(trace, EvalResult) else EvalResult(CaseStatus.PASSED, trace=trace)


def register(registry):
    registry.register(
        EvalSuiteSpec("l3_tools", (ResourceMode.ISOLATED_WRITE,), (ModelMode.REPLAY,),
                      external_deps=("mcp", "loopback-http"),
                      side_effects=SideEffectDeclaration(reads=("versioned fixtures",), writes=("isolated SQLite",)),
                      tags=("l3",)),
        (EvalCase(case_id, tags=(case_id,),
                  input_files=(SEED, DEV, FROZEN, BLIND, MCP_SOURCE, ACTUARIAL, CLAUSE, CLAUSE_LAYOUT))
         for case_id in _CHECKS),
        _run,
    )
