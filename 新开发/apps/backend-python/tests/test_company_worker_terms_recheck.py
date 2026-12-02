"""Acquisition must recheck every trusted terms proof before retaining a candidate."""
import asyncio
import hashlib
import unittest
from unittest.mock import AsyncMock, Mock

from baoxian_api.company_worker import CompanyDocumentProcessor, CompanyTaskCancelled


class CompanyWorkerTermsRecheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bodies = {
            'https://example.test/history.pdf': b'%PDF-history',
            'https://example.test/parent.pdf': b'%PDF-parent',
        }
        self.checks = [{'url': url, 'sha256': hashlib.sha256(body).hexdigest()}
                       for url, body in self.bodies.items()]
        self.candidate = {
            'productIds': [1], 'type': 'clause', 'matchStatus': 'matched',
            'downloadUrl': self.checks[0]['url'], 'versionStatus': 'historical',
            'rowTerms': self.checks[0], 'rowTermsChecks': self.checks,
            'matchEvidence': {'rowKey': 'history', 'reason': 'exact_filing_match'},
        }
        async def download(url, **kwargs):
            return {'ok': True, 'body': self.bodies[url], 'finalUrl': url}
        self.ingestion = Mock(
            download_candidate=AsyncMock(side_effect=download),
            ingest_candidate=AsyncMock(return_value={'status': 'downloaded', 'documentId': 10, 'sourceId': 20}),
            mark_attribution_pending=AsyncMock(),
        )
        self.review = Mock(record_document_attribution=Mock(return_value={'id': 30}))
        self.processor = CompanyDocumentProcessor('mysql://localhost/test', None, self.ingestion, self.review)
        self.processor.validate_acquisition_scope = AsyncMock(return_value=None)
        self.processor._owned_product_ids = AsyncMock(return_value={1})
        self.processor._record_changed_row = Mock(return_value=[])

    async def acquire(self, candidate=None, **kwargs):
        return await self.processor.acquire_candidate(42, candidate or self.candidate, task_id=None, **kwargs)

    async def test_historical_parent_change_blocks_link_and_preserves_trusted_proofs(self):
        self.bodies[self.checks[1]['url']] = b'%PDF-changed-parent'
        result = await self.acquire()
        self.assertEqual(result['reason'], 'identity_changed')
        self.assertEqual(result['attributionStatus'], 'pending')
        self.ingestion.ingest_candidate.assert_not_awaited()
        evidence = result['matchEvidence']
        self.assertEqual(evidence['termsUrl'], self.checks[1]['url'])
        self.assertEqual(evidence['expectedSha256'], self.checks[1]['sha256'])
        self.assertEqual(evidence['actualSha256'], hashlib.sha256(b'%PDF-changed-parent').hexdigest())
        pending = self.review.record_document_attribution.call_args.args[1]
        self.assertEqual(pending['rowTermsChecks'], self.checks)
        self.assertEqual(pending['rowTerms'], self.checks[0])

    async def test_one_of_multiple_terms_changes_blocks_other_material(self):
        self.bodies[self.checks[1]['url']] = b'%PDF-changed-second'
        result = await self.acquire({**self.candidate, 'type': 'rate_table',
                                     'downloadUrl': 'https://example.test/rates.pdf'})
        self.assertEqual(result['reason'], 'identity_changed')
        self.ingestion.ingest_candidate.assert_not_awaited()
        self.assertEqual([c.args[0] for c in self.ingestion.download_candidate.await_args_list],
                         [c['url'] for c in self.checks])

    async def test_all_proofs_cached_but_target_terms_original_is_reused(self):
        cache = {}
        rate = {**self.candidate, 'type': 'rate_table', 'downloadUrl': 'https://example.test/rates.pdf'}
        await asyncio.gather(self.acquire(rate, row_checks=cache), self.acquire(row_checks=cache))
        second_clause = {**self.candidate, 'downloadUrl': self.checks[1]['url'], 'rowTerms': self.checks[1]}
        result = await self.acquire(second_clause, row_checks=cache)
        self.assertEqual(result['linkedProductIds'], [1])
        self.assertEqual(self.ingestion.download_candidate.await_count, 2)
        retained = self.ingestion.ingest_candidate.call_args.kwargs
        self.assertEqual(retained['downloaded']['body'], b'%PDF-parent')
        self.assertEqual(self.ingestion.ingest_candidate.call_args.args[1]['rowTermsChecks'], self.checks)

    async def test_cache_does_not_hide_different_expected_proof(self):
        cache = {}
        await self.acquire(row_checks=cache)
        changed_proof = {**self.checks[1], 'sha256': 'a' * 64}
        result = await self.acquire({**self.candidate, 'rowTermsChecks': [self.checks[0], changed_proof]},
                                    row_checks=cache)
        self.assertEqual(result['reason'], 'identity_changed')

    async def test_unreadable_additional_terms_enters_review(self):
        self.ingestion.download_candidate.side_effect = [
            {'ok': True, 'body': b'%PDF-history'}, {'ok': False, 'reason': 'timeout'},
        ]
        result = await self.acquire()
        self.assertEqual(result['reason'], 'row_terms_unverified')
        self.assertEqual(result['attributionStatus'], 'pending')
        self.assertEqual(result['matchEvidence']['termsUrl'], self.checks[1]['url'])
        self.ingestion.mark_attribution_pending.assert_awaited_once()
        self.ingestion.ingest_candidate.assert_not_awaited()

    async def test_cancellation_during_additional_proof_prevents_retention_and_review(self):
        cancelled = False
        self.processor.tasks.get = Mock(side_effect=lambda _: {'status': 'cancelled' if cancelled else 'running'})
        async def download(url, **kwargs):
            nonlocal cancelled
            if url == self.checks[1]['url']:
                cancelled = True
            return {'ok': True, 'body': self.bodies[url]}
        self.ingestion.download_candidate.side_effect = download
        with self.assertRaises(CompanyTaskCancelled):
            await self.processor.acquire_candidate(42, self.candidate, task_id=7)
        self.assertEqual(self.ingestion.download_candidate.await_count, 2)
        self.ingestion.ingest_candidate.assert_not_awaited()
        self.review.record_document_attribution.assert_not_called()

    async def test_single_terms_legacy_candidate_still_reuses_original(self):
        candidate = {k: v for k, v in self.candidate.items() if k != 'rowTermsChecks'}
        result = await self.acquire(candidate)
        self.assertEqual(result['attributionStatus'], 'linked')
        self.ingestion.download_candidate.assert_awaited_once()
        self.assertEqual(self.ingestion.ingest_candidate.call_args.kwargs['downloaded']['body'], b'%PDF-history')

    async def test_cached_parent_failure_blocks_later_material_without_linking(self):
        self.bodies[self.checks[1]['url']] = b'%PDF-changed-parent'
        cache = {}
        await self.acquire(row_checks=cache)
        result = await self.acquire({**self.candidate, 'type': 'cash_value_table',
                                     'downloadUrl': 'https://example.test/cash.pdf'}, row_checks=cache)
        self.assertEqual(result['attributionStatus'], 'pending')
        self.assertEqual(result['matchEvidence']['termsUrl'], self.checks[1]['url'])
        self.assertEqual(self.ingestion.download_candidate.await_count, 2)
        self.ingestion.ingest_candidate.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
