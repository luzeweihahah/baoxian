"""Organize retained product identities and product materials for one legal entity."""

import asyncio
from collections import Counter, defaultdict

from .companies import CompanyNotFoundError
from .company_adapter import normalize_text
from .official_identity import _association_code
from .products import MATERIAL_LABELS, ProductNotFoundError, _material_detail


def _attach_originals(report, rows, checks):
    originals, links = {}, {}
    by_product = defaultdict(lambda: defaultdict(list))
    references = {}
    for row in rows:
        digest, document_id = row['sha256'], row['documentId']
        originals.setdefault(digest, {
            'sha256': digest, 'storage_key': row['storageKey'], 'mime_type': row['mimeType'], 'size': row['size'],
        })
        if document_id not in links:
            links[document_id] = {
                'document_id': document_id, 'sha256': digest, 'type': row['type'],
                'status': row['linkStatus'] if row['productId'] is not None else 'pending_identity',
                'product_url': row['productUrl'], 'filename': row['filename'], 'sources': [],
            }
            by_product[row['productId']][row['type']].append(links[document_id])
        reference = {
            'source_url': row['sourceUrl'], 'download_url': row['downloadUrl'], 'snapshot_kind': row['snapshotKind'],
            'snapshot_key': row['snapshotKey'], 'page_title': row['pageTitle'], 'supporting_text': row['supportingText'],
        }
        key = (document_id, *reference.values())
        if key not in references:
            references[key] = {**reference, 'observations': []}
            links[document_id]['sources'].append(references[key])
        references[key]['observations'].append({
            'source_id': row['sourceId'], 'task_id': row['taskId'], 'fetched_at': row['fetchedAt'],
            'product_ids': row['productIds'],
        })
    for series in report['series']:
        for version in series['versions']:
            product_id = version['product_id']
            attachments = by_product.get(product_id, {})
            current_types = {kind for kind, links in attachments.items()
                             if any(link['status'] == 'current' for link in links)}
            for kind, label in MATERIAL_LABELS.items():
                material = _material_detail(kind, label, current_types, checks.get(product_id, {}),
                                            version['association_records'])
                if material['status'] == 'not_run':
                    material['status'] = 'not_acquired'
                version['attachments'].append({**material, 'originals': attachments.pop(kind, [])})
            for kind, links in attachments.items():
                version['attachments'].append({
                    'type': kind,
                    'status': 'downloaded' if kind in current_types else 'not_acquired',
                    'originals': links,
                })
    report['pending_attachments'] = [link for links in by_product.get(None, {}).values() for link in links]
    report['originals'] = originals


class CompanyProductArchive:
    def __init__(self, companies, products, documents):
        self.companies = companies
        self.products = products
        self.documents = documents

    def _read_catalog(self, company_id, product_id):
        company = next((item for item in self.companies.list() if item['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        identities = self.products.list_catalog_products(company_id, include_records=True)
        selected = [item for item in identities if product_id is None or item['id'] == product_id]
        if product_id is not None and not selected:
            raise ProductNotFoundError(product_id)

        filings = {item['id']: _association_code(item) for item in identities}
        filings_by_name = Counter((normalize_text(item['name']), filings[item['id']][0]) for item in identities)
        series = {}
        for item in selected:
            key = normalize_text(item['name'])
            code, reason = filings[item['id']]
            if code and filings_by_name[key, code] > 1:
                reason = 'duplicate_filing_version'
            grouping = series.setdefault(key, {
                'key': key, 'name': item['name'], 'grouping': 'normalized_product_name', 'versions': [],
            })
            grouping['versions'].append({
                'product_id': item['id'], 'name': item['name'], 'sales_status': item['salesStatus'],
                'filing_number': code, 'filing_evidence': item.get('filingEvidence', []),
                'identity_status': 'pending_identity' if reason else 'confirmed', 'identity_reason': reason,
                'association_records': item.get('associationRecords', []), 'attachments': [],
            })
        return {'company': company, 'series': list(series.values())}

    async def read(self, company_id, *, product_id=None):
        report = await asyncio.to_thread(self._read_catalog, company_id, product_id)
        rows, checks = await asyncio.gather(
            self.documents.list_product_material_sources(company_id, product_id),
            asyncio.to_thread(self.products.list_material_checks, company_id, product_id=product_id),
        )
        _attach_originals(report, rows, checks)
        return report

    async def read_original(self, company_id, document_id):
        return await self.documents.get_product_material_original(company_id, document_id)
