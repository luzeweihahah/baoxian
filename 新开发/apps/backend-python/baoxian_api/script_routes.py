"""Authenticated HTTP routes and schemas for insurance communication script search."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


SCRIPTS_SEARCH_PATH = "/api/insurance/scripts/search"
ScriptScenario = Literal[
    "product_intro",
    "quote_illustration",
    "dividend_solvency",
    "product_comparison",
    "objection_handling",
    "clause_qa",
]
ScriptProductCategory = Literal[
    "general",
    "annuity",
    "dividend_annuity",
    "whole_life",
    "critical_illness",
    "medical",
    "term_life",
    "accident",
]


class ScriptSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[str, Field(min_length=1, max_length=500)]
    scenario: ScriptScenario | None = None
    product_category: ScriptProductCategory | None = None
    top_k: Annotated[int, Field(strict=True, ge=1, le=5)] = 3


class ScriptSearchItem(BaseModel):
    script_code: str
    version: int
    scenario: ScriptScenario
    product_category: ScriptProductCategory
    title: str
    summary: str
    response_structure: list[str]
    script_template: str
    slots: list[str]
    compliance_warnings: list[str]


class ScriptSearchResult(BaseModel):
    query: str
    scenario: ScriptScenario | None = None
    product_category: ScriptProductCategory | None = None
    publishSeq: int
    tokenizerVersion: str
    items: list[ScriptSearchItem]
    totalMatched: int
    notice: str


def mount_script_routes(router, service):
    from fastapi import HTTPException

    @router.post(SCRIPTS_SEARCH_PATH, response_model=ScriptSearchResult)
    def search_insurance_scripts(data: ScriptSearchInput):
        try:
            return service.search(
                data.query,
                scenario=data.scenario,
                product_category=data.product_category,
                top_k=data.top_k,
            )
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"话术检索服务暂不可用: {exc}") from None
