"""Local stdio adapter for the insurance conversation and illustration HTTP API."""

import asyncio
from ipaddress import ip_address
import json
import os
from typing import Annotated
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field, StringConstraints

from .illustration import Conditions, RateConditions
from .illustration_tools import YearsInput


_Handle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
_Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
_ProductId = Annotated[int, Field(strict=True, gt=0)]
_READ_ONLY = ToolAnnotations(readOnlyHint=True)


def _loopback_origin(value: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
        if (url.scheme in {'http', 'https'} and not url.userinfo and url.path == '/'
                and not url.query and not url.fragment and ip_address(url.host).is_loopback):
            return url
    except (ValueError, httpx.InvalidURL):
        pass
    raise ValueError('INSURANCE_MCP_BASE_URL must be a loopback origin, e.g. http://127.0.0.1:3001')


def _result(payload: dict, *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type='text', text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
        isError=error,
    )


def _error(code: str, message: str, **details) -> CallToolResult:
    return _result(dict(code=code, message=message, **details), error=True)


def build_server(api: httpx.AsyncClient) -> FastMCP:
    server = FastMCP('Insurance Agent', log_level='WARNING', instructions=(
        '使用网页或本工具返回的 conversation_id 续接会话。为每个新输入生成 request_id。'
        '响应丢失时保留原输入和请求 ID 重试。可先读回会话历史。'
        '按所问展示数值，并保留 answer 中与结果有关的条件、计算基数和换算步骤。'
        '直接试算时按问题选择保费换算、指定年度查询或完整演示工具。'
        '现金价值显示一位小数。完整逐年表从保单年度 1 开始，源表第 0 年现价可单独显示。'
    ))

    async def forward(method: str, path: str, **kwargs) -> CallToolResult:
        try:
            response = await api.request(method, path, **kwargs)
        except httpx.TimeoutException:
            return _error('service_timeout', '本机保险服务响应超时。请查历史或使用相同请求 ID 和原输入重试。')
        except httpx.RequestError:
            return _error('service_unreachable', '无法连接本机保险服务。')

        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or response.is_redirect:
            return _error('invalid_service_response', '本机保险服务返回了无法读取的响应。',
                          http_status=response.status_code)
        return _result(payload, error=not response.is_success)

    @server.tool()
    async def insurance_chat(
        request_id: _Handle,
        message: _Message,
        conversation_id: _Handle | None = None,
        product_id: _ProductId | None = None,
    ) -> CallToolResult:
        """提交保险对话回合。省略会话 ID 开始新会话，传入已有 ID 续接。每个新输入使用新的请求 ID。
        answer 是保险助手的答复，包含该问题所需的计算过程。result 是本轮试算数据。用户明确要求完整演示时，result.display 为 full。
        """
        return await forward('POST', '/api/insurance/chat', json={
            'request_id': request_id, 'message': message,
            'conversation_id': conversation_id, 'product_id': product_id,
        })

    @server.tool(annotations=_READ_ONLY)
    async def list_insurance_conversations(
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> CallToolResult:
        """按最近更新时间列出本机用户的保险会话，支持分页。"""
        return await forward('GET', '/api/insurance/conversations', params={'limit': limit, 'offset': offset})

    @server.tool(annotations=_READ_ONLY)
    async def read_insurance_conversation(conversation_id: _Handle) -> CallToolResult:
        """读取指定保险会话的全部回合、试算、证据和失败状态。"""
        if conversation_id in {'.', '..'} or '/' in conversation_id or '\\' in conversation_id:
            return _error('validation_error', '会话 ID 必须是单一标识。')
        return await forward('GET', '/api/insurance/conversations/' + quote(conversation_id, safe=''))

    @server.tool(annotations=_READ_ONLY)
    async def calculate_insurance_premium(product_id: _ProductId, conditions: RateConditions) -> CallToolResult:
        """用投保年龄、性别、交费年限及已知保额或保费换算，返回保费、总保费、基本保额和费率口径。"""
        return await forward('POST', f'/api/products/{product_id}/illustration/premium',
                             json=conditions.model_dump(mode='json'))

    @server.tool(annotations=_READ_ONLY)
    async def query_insurance_years(product_id: _ProductId, query: YearsInput) -> CallToolResult:
        """查询明确指定的保单年度及指标，返回逐个年度的值与计算口径。趸交的 payment_years 为 1。"""
        return await forward('POST', f'/api/products/{product_id}/illustration/years',
                             json=query.model_dump(mode='json'))

    @server.tool(annotations=_READ_ONLY)
    async def insurance_illustration(product_id: _ProductId, conditions: Conditions) -> CallToolResult:
        """按产品 ID 和试算条件直接生成完整逐年演示。用户要求完整演示时使用；此调用不创建会话。"""
        return await forward('POST', f'/api/products/{product_id}/illustration/full',
                             json=conditions.model_dump(mode='json'))

    return server


async def _run(origin: httpx.URL, token: str) -> None:
    async with httpx.AsyncClient(
        base_url=origin,
        headers={'Authorization': f'Bearer {token}'},
        timeout=httpx.Timeout(300.0, connect=5.0),
        trust_env=False,
        follow_redirects=False,
    ) as api:
        await build_server(api).run_stdio_async()


def main() -> None:
    try:
        origin = _loopback_origin(os.environ.get('INSURANCE_MCP_BASE_URL', 'http://127.0.0.1:3001'))
        token = os.environ.get('INTERNAL_API_TOKEN', '')
        if not token or any(not 33 <= ord(character) <= 126 for character in token):
            raise ValueError('INTERNAL_API_TOKEN must be set to a valid bearer token')
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    asyncio.run(_run(origin, token))


if __name__ == '__main__':
    main()
