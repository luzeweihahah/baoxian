import unittest
from unittest.mock import AsyncMock, Mock

import httpx

from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_upstream import CompanyUpstream, SourceObservation


class UpstreamReviewGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_pdf_timeout_retries_the_configured_number_of_attempts(self):
        outcomes = [httpx.ReadTimeout('first request timed out'), httpx.Response(
            200, content=b'%PDF-1.4 controlled original', headers={'content-type': 'application/pdf'},
        )]
        calls = []

        def fetch(request):
            calls.append(str(request.url))
            result = outcomes.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            settings = {'retryAttempts': 2, 'requestTimeoutMs': 1000, 'domainIntervalMs': 0}
            gateway = CompanyHttpGateway(client, lambda: settings, AsyncMock())
            result = await gateway.fetch_pdf('https://example.test/report.pdf', allow_archive=False)
        self.assertTrue(result['ok'])
        self.assertEqual(calls, ['https://example.test/report.pdf'] * 2)

    async def test_refresh_preserves_a_good_sibling_after_a_conflicting_filing(self):
        tasks = Mock()
        upstream = CompanyUpstream('mysql://test:test@localhost/test', tasks, AsyncMock())
        upstream.reviews = Mock()
        upstream.reviews.record.return_value = 19
        upstream._find_company = AsyncMock(return_value={'id': 1, 'name': '公司'})
        upstream._body = AsyncMock()
        upstream._publish = Mock(return_value=42)
        upstream.refresh = Mock()

        async def process(company, category, publish, retry):
            for period, issues in [('2026-Q1', [{'reason': 'summary_statement_mismatch', 'field': 'netProfit'}]),
                                   ('2026-Q2', [])]:
                await publish(SourceObservation(
                    category=category, source='exchange', source_scope='issuer', report_period=period,
                    fetched_at='2026-06-30T12:00:00Z', source_url='https://example.test/report.pdf',
                    unit='amount', content_type='application/pdf', body=b'controlled original',
                    facts={'securities_filing': {'issues': issues}},
                ))
            return {'failures': []}

        upstream.refresh.process = process
        await upstream._process_refresh(5, 'unit', 1, {'live_refresh': 'securities_quarterly_report'})

        self.assertEqual(upstream._publish.call_count, 1)
        self.assertEqual(upstream._publish.call_args.args[2]['report_period'], '2026-Q2')
        result = tasks.finish_company_upstream_unit.call_args.kwargs
        self.assertEqual(result['state'], 'partial_failed')
        self.assertEqual(result['result']['failures'][0]['review_id'], 19)
