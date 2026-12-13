"""Shared product catalog entry points and the existing task receipt format."""

from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from json import dumps
from math import ceil

from .company_adapter import normalize_text
from .official_catalog import CatalogPage, CatalogQuery, CatalogReader, CatalogSource
from .official_identity import (
    catalog_page_row, is_acquirable_material, project_catalog_candidate, read_official_filing, resolve_catalog,
)


def failure_receipt(receipt, code, message, **details):
    scope = receipt['queryScope']
    return {
        'url': receipt['sourcePageUrl'] or receipt['requestedUrl'],
        'code': code, 'productIds': scope['productIds'], 'queryScope': scope,
        'message': f"官网{scope['salesStatus']}目录第 {scope['pageIndex'] + 1} 页读取失败：{message}", **details,
    }


def candidate_reference(candidate):
    if 'attachmentRef' not in candidate:
        ids = candidate.get('identityCandidateProductIds', candidate['productIds'])
        return ('html', candidate['sourcePageUrl'], candidate['type'], candidate['downloadUrl'], tuple(ids))
    ref = candidate['attachmentRef']
    row = ref['row']
    return row['catalog_key'], row['row_key'], row['version_key'], ref['field'], ref['item_key']


class ProductCatalog:
    def __init__(self, provider, company, products):
        self.company, self.products = company, products
        selector = getattr(type(provider), 'catalog_for', None)
        self.adapter = selector(provider, company, products) if selector else provider
        self.gateway = getattr(provider, 'gateway', None)
        self.read_filing = getattr(self.adapter, 'read_filing', None)
        self.reader = CatalogReader(self.adapter)
        roots = self.adapter.list_catalogs()
        labels = Counter(entry.sales_status or entry.label for entry in roots)
        self.entries = {entry.key if labels[entry.sales_status or entry.label] > 1
                        else entry.sales_status or entry.label: entry for entry in roots}
        self.cursors = {}
        self.children = {}

    @property
    def statuses(self):
        return tuple(self.entries)

    async def query(self, sales_status, page_index, page_size, keyword, writable_ids, catalog_ref=None):
        if catalog_ref is not None and (not isinstance(catalog_ref, str) or catalog_ref not in self.children):
            raise ValueError('unknown_child_catalog_reference')
        if not isinstance(sales_status, str) or (catalog_ref is None and sales_status not in self.entries):
            raise ValueError('unknown_catalog_sales_status')
        if type(page_index) is not int or page_index < 0 or type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError('invalid_catalog_pagination')
        if not isinstance(keyword, str):
            raise ValueError('catalog_keyword_must_be_a_string')
        child, parent_name = self.children.get(catalog_ref, (None, None))
        entry = child.entry if child else self.entries[sales_status]
        if child and sales_status != (entry.sales_status or entry.label):
            raise ValueError('child_catalog_sales_status_mismatch')
        first = entry.first_cursor
        key = (catalog_ref or sales_status, page_size, keyword, page_index)
        if page_index == 0:
            cursor = first
        elif entry.sequential_pages and type(first) is int:
            cursor = first + page_index
        elif key in self.cursors:
            cursor = self.cursors[key]
        else:
            raise ValueError('catalog_page_requires_previous_cursor')
        query = CatalogQuery(entry, cursor, page_size, keyword, child.parent if child else None)
        if not writable_ids:
            page = CatalogPage(CatalogSource(entry.url))
        else:
            page = await self.reader.read_page(query, refresh=True)
        next_key = (*key[:3], page_index + 1)
        if page.next_cursor is not None:
            self.cursors[next_key] = page.next_cursor
        else:
            self.cursors.pop(next_key, None)

        children = []
        names_by_row = {row.ref: normalize_text(row.name) for row in page.rows}
        for reference in page.child_queries:
            digest = sha256(dumps(asdict(reference), sort_keys=True).encode()).hexdigest()
            self.children[digest] = reference, names_by_row.get(reference.parent)
            children.append({'catalogRef': digest, 'label': reference.entry.label,
                             'salesStatus': reference.entry.sales_status or reference.entry.label,
                             'parentRef': asdict(reference.parent)})
        products_by_name = {}
        for product in self.products:
            products_by_name.setdefault(normalize_text(product['name']), []).append(product['id'])
        rows, unmatched, candidates, failures, matched = [], [], [], [], set()
        materials = []
        for row in page.rows:
            raw = dict(row.raw) if row.raw is not None else asdict(row)
            rows.append(raw)
            identity = catalog_page_row(row, query, entry.sales_status)
            ids = products_by_name.get(identity['nameKey'], [])
            if not ids:
                unmatched.append(raw)
            matched.update(ids)
            candidates.extend({**item, 'productIds': ids, 'identityName': identity['nameKey'], 'matchStatus': 'unmatched'}
                              for item in identity['candidates'] if is_acquirable_material(item))
            materials.extend(identity['materials'])
            failures.extend({**item, 'productIds': ids} for item in identity['attachmentFailures'])
        for candidate in page.scoped_candidates:
            ids = candidate['productIds']
            if keyword and not any(keyword in p['name'] for p in self.products if p['id'] in ids):
                continue
            matched.update(ids)
            candidates.append(candidate)

        covered_ids = [p['id'] for p in self.products if p['id'] in writable_ids and keyword in p['name']
                       and (child is None or normalize_text(p['name']) == parent_name)]
        total = page.reported_pages
        if total is None and page.reported_total is not None:
            total = ceil(page.reported_total / page_size)
        if total is None and not page.failures and page.next_cursor is None:
            total = page_index + 1
        # CatalogReader checks terminal source counts before keyword filtering. Its
        # structured failures must also gate negative coverage for single-page queries.
        complete = page_index == 0 and page.next_cursor is None and not page.failures
        receipt = {
            'status': ('unsearched' if not writable_ids else 'failed' if page.failures
                       else 'complete' if complete else 'partial'),
            'queryScope': {'companyId': self.company['id'], 'salesStatus': sales_status, 'requestStatus': entry.label,
                           'pageIndex': page_index, 'pageSize': page_size, 'keyword': keyword, 'productIds': covered_ids},
            'entryUrl': entry.url, 'requestedUrl': page.requested_url or page.source.url,
            'sourcePageUrl': page.source.url, 'contentType': page.content_type, 'totalPages': total,
            'nextPageIndex': page_index + 1 if page.next_cursor is not None else None,
            'rows': rows, 'unmatchedRows': unmatched, 'candidates': candidates,
            'materials': materials, 'attachmentFailures': failures,
            'matchedProductIds': [p['id'] for p in self.products if p['id'] in writable_ids & matched],
            'notFoundProductIds': [pid for pid in covered_ids if pid not in matched]
                                  if complete and child is None and not entry.scoped else [],
            'unsearchedProductIds': [p['id'] for p in self.products if p['id'] in writable_ids
                                     and p['id'] not in covered_ids and p['id'] not in matched],
            'failure': None, 'keywordMode': page.keyword_mode, 'catalogKey': entry.key,
            'catalogCoverage': 'targeted' if entry.scoped else 'child' if child else 'catalog',
            'catalogs': [{'salesStatus': status, 'label': root.label} for status, root in self.entries.items()],
            'childCatalogs': children,
        }
        if child:
            receipt['queryScope']['catalogRef'] = catalog_ref
        if page.failures:
            failure = page.failures[0]
            receipt['failure'] = {**failure_receipt(receipt, failure.code, failure.message, **failure.details),
                                  'url': failure.url or page.source.url}
        receipt['catalogFailures'] = [asdict(failure) for failure in page.failures]
        return receipt

    async def resolve(self, *, writable_ids=None, page_size=100, name_key=None):
        catalog = await self.reader.walk(page_size=page_size)
        observed_at = datetime.now(timezone.utc).isoformat()
        writable_ids = {p['id'] for p in self.products} if writable_ids is None else set(writable_ids)

        async def read_filing(url):
            if self.read_filing is not None:
                return await self.read_filing(url)
            return await read_official_filing(self.gateway, url)

        receipt = await resolve_catalog(catalog, self.products, read_filing, writable_ids=writable_ids, name_key=name_key)
        receipt['catalogCoverage'] = [
            {'catalogKey': scope.entry.key, 'sourceUrl': scope.entry.url,
             'salesStatus': scope.entry.sales_status, 'parent': asdict(scope.parent) if scope.parent else None,
             'targeted': scope.entry.scoped, 'unit': 'directory_row', 'observedAt': observed_at,
             'observedCount': scope.observed_rows, 'declaredTotal': scope.reported_total,
             'observedPages': len(scope.pages), 'reportedPages': scope.reported_pages,
             'failures': [{'url': failure.url, 'message': failure.message} for failure in scope.failures],
             'complete': scope.complete}
            for scope in catalog.coverage
        ]
        scoped_pages = [page for scope in catalog.coverage if scope.entry.scoped for _, page in scope.pages]
        if scoped_pages:
            receipt['coverageComplete'] = False
            receipt['searchedPages'] = list(dict.fromkeys(url for page in scoped_pages for url in page.source_pages))
            if receipt['searchedPages']:
                receipt['searchedProductIds'] = [p['id'] for p in self.products if p['id'] in writable_ids]
                receipt['unsearchedProductIds'] = []
            else:
                receipt['unsearchedProductIds'] = [p['id'] for p in self.products if p['id'] in writable_ids]
            receipt['notFoundProductIds'] = []
            receipt['candidates'] = [
                item for page in scoped_pages for candidate in page.scoped_candidates
                if ((item := project_catalog_candidate(candidate, writable_ids))['productIds']
                    or not candidate['productIds'])
            ]
            receipt['identityCandidates'] = [candidate for page in scoped_pages for candidate in page.scoped_candidates]
        return receipt
