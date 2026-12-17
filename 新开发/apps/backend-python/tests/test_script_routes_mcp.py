import json
from pathlib import Path
import tempfile
import unittest

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
import httpx

from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.insurance_scripts import InMemoryScriptService
from baoxian_api.script_routes import mount_script_routes


SEED_PATH = Path(__file__).resolve().parents[3] / "config" / "hermes-insurance" / "scripts-seed.json"


def _sample_large_company_materials(company_id: int) -> dict:
    return {
        "company": {"id": company_id, "name": "友邦人寿保险有限公司"},
        "quarters": [
            {
                "period": "2025Q4",
                "status": "complete",
                "missing_fields": [],
                "discoveries": [],
                "reports": [
                    {
                        "current": True,
                        "status": "verified",
                        "candidate": {
                            "reportPeriod": "2025Q4",
                            "version": "revised",
                            "disclosedOn": "2026-02-10",
                        },
                        "original": {
                            "url": "https://example.com/aia-2025q4-revised.pdf",
                            "original_url": "https://example.com/aia-2025q4-revised.pdf",
                            "sha256": "a" * 64,
                        },
                        "facts": {
                            "coreSolvencyRatio": {
                                "value": "245.6",
                                "unit": "%",
                                "period": "2025Q4",
                                "evidence": {"page": 2, "row": 1, "column": 2},
                            },
                            "comprehensiveSolvencyRatio": {
                                "value": "412.3",
                                "unit": "%",
                                "period": "2025Q4",
                                "evidence": {"page": 2, "row": 2, "column": 2},
                            },
                            "extraNarrative": {"value": "x" * 12000, "unit": "text", "evidence": {}},
                        },
                        "issues": [],
                    }
                ],
            }
        ],
        "coverage": {"scopes": []},
    }


def _build_script_test_app(creds: ClientCredentials, script_service: InMemoryScriptService) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def auth(request: Request, call_next):
        auth_header = request.headers.get("authorization", "")
        principal = None
        if auth_header.startswith("Bearer "):
            principal = creds.resolve(auth_header.removeprefix("Bearer "))
        if principal is None:
            return JSONResponse(status_code=401, content={"code": "unauthorized"})
        request.state.principal = principal
        return await call_next(request)

    router = APIRouter()
    mount_script_routes(router, script_service)
    app.include_router(router)
    app.state.script_router = router
    return app


class ScriptRoutesAndProjectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.creds = ClientCredentials(Path(self._tmp.name) / "creds.sqlite3")
        self.token = self.creds.issue("tenant-a", "person-1", "workbuddy")
        self.script_service = InMemoryScriptService()
        seed_records = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        self.script_service.import_seed_records(seed_records, publish=True, actor="test")
        self.app = _build_script_test_app(self.creds, self.script_service)

    def tearDown(self):
        self._tmp.cleanup()

    def test_http_script_search_route_auth_and_results(self):
        # Verify credential resolution and route contract
        self.assertIsNone(self.creds.resolve("invalid-token"))
        principal = self.creds.resolve(self.token)
        self.assertIsNotNone(principal)
        self.assertEqual(principal.tenant_id, "tenant-a")

        from baoxian_api.script_routes import SCRIPTS_SEARCH_PATH, ScriptSearchInput, ScriptSearchResult
        openapi = self.app.openapi()
        self.assertIn(SCRIPTS_SEARCH_PATH, openapi["paths"])
        self.assertIn("post", openapi["paths"][SCRIPTS_SEARCH_PATH])
        route = next(r for r in self.app.state.script_router.routes if getattr(r, "path", None) == SCRIPTS_SEARCH_PATH)
        self.assertIn("POST", route.methods)

        body = route.endpoint(
            ScriptSearchInput(
                query="客户担心分红实现率波动达不到演示怎么办",
                scenario="objection_handling",
                top_k=3,
            )
        )
        validated = ScriptSearchResult.model_validate(body)
        self.assertEqual(validated.items[0].script_code, "OBJ_DIVIDEND_FLUCTUATION")
        self.assertIn("业务工具实际返回为准", validated.notice)

        empty = route.endpoint(ScriptSearchInput(query="男0岁趸交2000第5年现价是多少"))
        validated_empty = ScriptSearchResult.model_validate(empty)
        self.assertEqual(validated_empty.items, [])

    def test_company_material_routes_source_supports_detail_and_offset_projection(self):
        route_src = (Path(__file__).resolve().parents[1] / "baoxian_api" / "company_material_routes.py").read_text(encoding="utf-8")
        query_src = (Path(__file__).resolve().parents[1] / "baoxian_api" / "company_materials.py").read_text(encoding="utf-8")
        self.assertIn("detail: Literal['current_solvency', 'solvency_history', 'coverage'] | None = None", query_src)
        self.assertIn("company_materials_agent_result(", route_src)

    def test_registered_tools_are_read_only_for_acquisition_and_offer_pagination(self):
        import asyncio
        from baoxian_api.insurance_mcp import build_server
        async def registered():
            async with httpx.AsyncClient(base_url='http://127.0.0.1') as api:
                return {tool.name:tool for tool in await build_server(api).list_tools()}
        tools=asyncio.run(registered())
        self.assertIn('search_insurance_scripts',tools)
        self.assertFalse({'submit_company_document_task','get_crawl_task'} & tools.keys())
        props=tools['get_insurance_company_materials'].inputSchema['properties']
        self.assertIn('offset',props)
        self.assertIn('detail',props)
        self.assertIn('coverage',str(props['detail']))

if __name__ == "__main__":
    unittest.main()
