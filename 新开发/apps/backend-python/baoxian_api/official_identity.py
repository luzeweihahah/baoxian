"""Resolve rows from a single legal entity's catalog against its association index."""

import asyncio
from hashlib import sha256
from collections import Counter, defaultdict
from dataclasses import asdict
from urllib.parse import urlsplit

from .association_detail import inspect_terms_pdf
from .official_catalog import CatalogResult

from .company_adapter import normalize_text


def row_terms_proof(candidate):
    if candidate.get('matchStatus') == 'matched' and candidate.get('rowTerms'):
        row_key = (candidate.get('sourceRef') or {}).get('rowKey') or candidate['matchEvidence']['rowKey']
        return row_key, candidate['rowTerms']['sha256']
    return None


def catalog_gap_proofs(candidates, absent_materials):
    """Identify gaps whose absence depends on exactly one verified catalog row."""
    rows = defaultdict(set)
    for candidate in candidates:
        if candidate.get('matchStatus') == 'matched':
            for product_id in candidate['productIds']:
                rows[product_id].add(row_terms_proof(candidate))
    return {key: next(iter(rows[key[0]])) for key in absent_materials
            if len(rows[key[0]]) == 1 and None not in rows[key[0]]}


def catalog_gap_marker(proof, run_marker=None):
    # Stored on the raw not_found check. Public reasons are derived from the association disclosure.
    return ':'.join(['catalog_row', *proof, *([run_marker] if run_marker else [])])


def _association_code(product):
    records = product.get('filingEvidence', [])
    filings = [record.get('filing') or {} for record in records]
    if (any(filing.get('status') == 'company_conflict' for filing in filings)
            or any((record.get(field) or {}).get('status') == 'conflict'
                   for record in records for field in ('company', 'latestCompany'))):
        return None, 'association_company_conflict'
    codes = {filing['normalized'] for filing in filings
             if filing.get('status') in ('verified', 'structured_only', 'homepage_only') and filing.get('normalized')}
    if len(codes) > 1 or any(filing.get('status') in ('conflict', 'unreliable') for filing in filings):
        return None, 'association_filing_conflict'
    if len(codes) == 1 and all(filing.get('normalized') in codes for filing in filings):
        return next(iter(codes)), None
    return None, 'association_filing_missing'


def company_product_identities(products):
    """Resolve one legal entity's product identities before applying a product filter."""
    by_name, by_code = defaultdict(list), defaultdict(set)
    filings = {}
    for product in products:
        product_id = product['id']
        by_name[normalize_text(product['name'])].append(product_id)
        filings[product_id] = _association_code(product)
        for record in product.get('filingEvidence', []):
            filing = record.get('filing') or {}
            if filing.get('normalized'):
                by_code[filing['normalized']].add(product_id)

    results = {}
    for ids in by_name.values():
        codes = {filings[product_id][0] for product_id in ids}
        unresolved = len(ids) > 1 and (None in codes or len(codes) != len(ids))
        for product_id in ids:
            code, reason = filings[product_id]
            if reason not in ('association_company_conflict', 'association_filing_conflict'):
                if unresolved:
                    reason = 'same_name_unresolved'
                elif code and len(by_code[code]) > 1:
                    reason = 'duplicate_filing_version'
            results[product_id] = code, reason, ids
    return results


def _failure_applies(failure, name, code):
    scope = failure.get('identityScope')
    return not scope or not code or name in scope['names'] or code in scope['filings']


async def resolve_official_rows(products, rows, failures, read_filing, *, decisions=None):
    products_by_name, rows_by_name = defaultdict(list), defaultdict(list)
    for product in products:
        products_by_name[normalize_text(product['name'])].append(product)
    for row in rows:
        rows_by_name[row['nameKey']].append(row)

    probes, resolved, attachment_failures = {}, [], []
    confirmed_ids, unconfirmed = set(), []
    for name, alternatives in rows_by_name.items():
        identities = products_by_name.get(name, [])
        if not identities:
            continue
        association = [_association_code(product) for product in identities]
        relevant_failures = [failure for failure in failures
                             if any(_failure_applies(failure, name, code) for code, _ in association)]
        lookup_needed = not relevant_failures and any(code for code, _ in association)
        official = []
        for row in alternatives:
            urls = row.get('termsUrls', (row['termsUrl'],) if row['termsUrl'] else ())
            official.append(await _probe_terms(urls, read_filing, probes) if lookup_needed else
                            {'status': 'missing' if not urls else 'not_read'})
        codes = [filing['normalized'] if _verified_terms(filing) else None
                 for filing in official]
        # Attested aliases compete once, without discarding any source row.
        groups = []
        for index, row in enumerate(alternatives):
            key = row.get('equivalenceKey')
            urls = tuple(sorted(set(row.get('termsUrls', ()))))
            groups.append(('equivalent', key, row['nameKey'], row.get('salesStatus'), urls)
                          if key and urls and row.get('versionStatus') == 'current'
                          else ('row', index))
        occurrences = Counter(code for code, _ in set(zip(codes, groups)))
        association_counts = Counter(code for code, _ in association)
        unresolved_ids = [product['id'] for product, (code, _) in zip(identities, association)
                          if not code or occurrences[code] != 1 or association_counts[code] != 1]
        evidence = {
            'association': [{'productId': product['id'], 'code': code, 'reason': reason,
                             'records': product.get('filingEvidence', [])}
                            for product, (code, reason) in zip(identities, association)],
            'official': [{'rowKey': row['rowKey'], 'sourceRef': row['sourceRef'], 'termsUrl': row['termsUrl'],
                          'filing': filing} for row, filing in zip(alternatives, official)],
            'catalogFailures': relevant_failures,
        }
        for row, code, filing in zip(alternatives, codes, official):
            matches = [product['id'] for product, (expected, _) in zip(identities, association)
                       if code and expected == code]
            product_ids = [product['id'] for product in identities]
            if relevant_failures:
                reason = 'incomplete_catalog'
            elif len(identities) == len(set(groups)) == 1 and association[0][1] == 'association_filing_missing':
                reason = 'unique_name'
            elif association_counts[None] or occurrences[None]:
                reasons = {reason for _, reason in association}
                reason = next((reason for reason in ('association_company_conflict', 'association_filing_conflict')
                               if reason in reasons), 'filing_evidence_incomplete')
            elif not matches:
                reason = 'filing_conflict'
                product_ids = unresolved_ids
            elif len(matches) > 1 or occurrences[code] > 1:
                reason = 'multiple_filing_matches'
                product_ids = matches
            else:
                reason = 'exact_filing_match'
                product_ids = matches
            matched = reason in ('unique_name', 'exact_filing_match')
            match_evidence = {**evidence, 'reason': reason, 'rowKey': row['rowKey']}
            if matched:
                confirmed_ids.update(product_ids)
            else:
                unconfirmed.extend({'productId': product_id, 'matchEvidence': match_evidence}
                                   for product_id in product_ids)
            if decisions is not None:
                decisions[row['rowKey']] = (matched, product_ids, match_evidence, filing)
            for candidate in row['candidates']:
                candidate = {**candidate, 'productIds': product_ids, 'matchEvidence': match_evidence,
                             'matchStatus': 'matched' if matched else 'ambiguous' if product_ids else 'unmatched'}
                if reason == 'exact_filing_match':
                    _attach_terms_proofs(candidate, filing, row['termsUrl'])
                resolved.append(candidate)
            attachment_failures.extend({**failure, 'productIds': product_ids, 'matchEvidence': match_evidence}
                                       for failure in row.get('attachmentFailures', []))
    return resolved, attachment_failures, [
        item for item in unconfirmed if item['productId'] not in confirmed_ids
    ]


def catalog_product(product):
    confirmed_name = product.get('confirmedName')
    confirmed_status = product.get('confirmedSalesStatus')
    result = {
        'id': product['id'],
        'name': confirmed_name if confirmed_name is not None else product['name'],
        'salesStatus': confirmed_status if confirmed_status is not None else product.get('salesStatus') or 'unknown',
    }
    if 'filingEvidence' in product:
        result['filingEvidence'] = product['filingEvidence']
    return result


async def expand_catalog_products(products, list_company_products):
    if not products:
        return products
    company_products = list(map(catalog_product, await asyncio.to_thread(list_company_products)))
    company_by_id = {product['id']: product for product in company_products}
    writable_ids = {product['id'] for product in products}
    selected = [company_by_id[product['id']] for product in products if product['id'] in company_by_id]
    names = {normalize_text(product['name']) for product in selected}
    additional = [
        product for product in company_products
        if product['id'] not in writable_ids and normalize_text(product['name']) in names
    ]
    return [*selected, *additional]


def project_catalog_candidate(candidate, writable_ids):
    identity_ids = candidate['productIds']
    product_ids = [product_id for product_id in identity_ids if product_id in writable_ids]
    if identity_ids != product_ids:
        return {**candidate, 'productIds': product_ids, 'identityCandidateProductIds': candidate.get('identityCandidateProductIds', identity_ids)}
    return candidate


async def read_official_filing(gateway, url, *, inspect=None):
    result = await gateway.fetch_pdf(url)
    if not result['ok']:
        return {'status': 'failed', 'homepage': {'source_url': url, 'page': 1,
                                                 'reason': result['reason'], 'message': result['message']}}
    return await asyncio.to_thread(inspect or inspect_terms_pdf, result['body'], result['finalUrl'])


async def _probe_terms(urls, read_filing, cache):
    evidence = []
    for url in dict.fromkeys(urls):
        if url not in cache:
            cache[url] = await read_filing(url)
        evidence.append((url, cache[url]))
    if not evidence:
        return {'status': 'missing'}
    if len(evidence) == 1:
        return evidence[0][1]
    details = [{'url': url, 'filing': filing} for url, filing in evidence]
    numbers = {filing.get('normalized') for _, filing in evidence}
    if len(numbers) == 1 and all(_verified_terms(filing) for _, filing in evidence):
        return {**evidence[0][1], 'termsEvidence': details,
                'termsChecks': [_terms_check(url, filing) for url, filing in evidence]}
    return {'status': 'conflict', 'termsEvidence': details}


def _verified_terms(filing):
    return (filing.get('status') == 'homepage_only' and filing.get('normalized')
            and (filing.get('homepage') or {}).get('sha256'))


def _terms_check(url, filing):
    return {'url': url, 'sha256': filing['homepage']['sha256']}


def _terms_checks(url, filing):
    return filing.get('termsChecks') or [_terms_check(url, filing)]


def _attach_terms_proofs(candidate, filing, terms_url, related_checks=()):
    own_checks = _terms_checks(terms_url, filing)
    chosen = next((check for check in own_checks if check['url'] == candidate['downloadUrl']), own_checks[0])
    candidate['rowTerms'] = chosen
    if candidate['type'] == 'clause':
        candidate['expectedSha256'] = chosen['sha256']
    if len(own_checks) > 1 or related_checks:
        candidate['rowTermsChecks'] = list({(c['url'], c['sha256']): c
                                            for c in [*own_checks, *related_checks]}.values())


def candidate_terms_checks(candidate):
    """Return every URL and expected hash to recheck before acquiring a matched candidate."""
    if candidate.get('matchStatus') != 'matched' or not candidate.get('rowTerms'):
        return ()
    return tuple(candidate.get('rowTermsChecks') or (candidate['rowTerms'],))


FORMAL_ATTACHMENT_TYPES = frozenset(('clause', 'prospectus', 'rate_table', 'cash_value_table'))


def is_acquirable_material(candidate):
    return (candidate['type'] in FORMAL_ATTACHMENT_TYPES
            or (candidate['type'] == 'other_material'
                and urlsplit(candidate['downloadUrl']).path.lower().endswith('.zip')))


def catalog_page_row(row, receipt_location, sales_status):
    query = receipt_location
    sales_status = row.sales_status or sales_status
    identity_key = row.ref.identity_key()
    source_ref = {
        'entryUrl': query.entry.url, 'catalogKey': row.ref.catalog_key,
        'rowKey': row.receipt_key or identity_key, 'officialRowKey': row.ref.row_key, 'versionKey': row.ref.version_key,
        'rowVersionRef': identity_key,
        'pageIndex': query.cursor, 'pageSize': query.page_size, 'keyword': query.keyword,
        'rowIndex': row.row_index, 'requestStatus': query.entry.label,
    }
    if row.parent:
        source_ref['parentRef'] = asdict(row.parent)
    candidates, failures, materials, terms = [], [], [], []
    for attachment in row.attachments:
        attachment_ref = asdict(attachment.ref_for(row.ref))
        ref = {**source_ref, 'field': attachment.field, 'itemKey': attachment.item_key}
        material = {'type': attachment.kind, 'status': attachment.status, 'raw': attachment.raw,
                    'downloadUrl': attachment.url, 'sourceCategory': attachment.source_category,
                    'sourcePageUrl': row.source.url, 'versionStatus': row.version_status,
                    'salesStatus': sales_status, 'sourceRef': ref, 'attachmentRef': attachment_ref}
        materials.append(material)
        if attachment.status == 'available' and attachment.url:
            candidate = {
                'type': attachment.kind, 'title': f'{row.name} {attachment.kind}', 'downloadUrl': attachment.url,
                'sourcePageUrl': row.source.url, 'sourceText': row.source.text or f'{row.name}: {attachment.field}',
                'snapshotKind': row.source.snapshot_kind, 'snapshotHtml': row.source.snapshot,
                'sourceRef': ref, 'attachmentRef': attachment_ref, 'versionStatus': row.version_status,
                'salesStatus': sales_status,
            }
            if row.version_evidence:
                candidate['versionEvidence'] = dict(row.version_evidence)
            candidates.append(candidate)
            if attachment.kind == 'clause':
                terms.append(attachment.url)
        elif attachment.kind in FORMAL_ATTACHMENT_TYPES and (attachment.status in ('invalid', 'available')
                or (query.entry.missing_is_failure and attachment.status == 'missing')):
            missing = attachment.status == 'missing'
            failures.append({**material, 'url': row.source.url, 'status': 'search_failed',
                             'fieldStatus': attachment.status,
                             'code': 'missing_attachment' if missing else 'invalid_attachment',
                             'message': f'官网附件字段 {attachment.field} 缺失' if missing else
                                        f'官网附件字段 {attachment.field} 无法解析为下载地址'})
    return {'nameKey': normalize_text(row.name), 'rowKey': identity_key, 'sourceRef': source_ref,
            'equivalenceKey': row.equivalence_key, 'salesStatus': sales_status, 'versionStatus': row.version_status,
            'termsUrl': terms[0] if terms else None, 'termsUrls': terms, 'candidates': candidates,
            'attachmentFailures': failures, 'materials': materials}


async def _resolve_historical(historical, current, decisions, products, read_filing, complete):
    resolved, failures, pending = [], [], []
    products_by_name, ancestry = defaultdict(list), {}
    products_by_filing = defaultdict(list)
    for product in products:
        name = normalize_text(product['name'])
        product_id = product['id']
        products_by_name[name].append(product_id)
        code, _ = _association_code(product)
        if code:
            products_by_filing[name, code].append(product_id)
    for row, parent_ref in historical:
        parent_key = parent_ref.identity_key() if parent_ref else None
        parent = decisions.get(parent_key)
        ids = parent[1] if parent and parent[1] else products_by_name[row['nameKey']]
        parent_evidence = parent[2] if parent else None
        parent_filing = parent[3] if parent else {}
        parent_verified = bool(complete and parent and parent[0] and _verified_terms(parent_filing))
        filing = await _probe_terms(row['termsUrls'], read_filing, {}) if parent_verified else {'status': 'not_read'}
        verified = False
        if parent_verified and _verified_terms(filing):
            if parent_filing['normalized'] == filing['normalized']:
                verified = True
            elif current[parent_key]['nameKey'] == row['nameKey']:
                previous_ids = products_by_filing[row['nameKey'], filing['normalized']]
                if previous_ids:
                    ids = previous_ids
                    verified = len(previous_ids) == 1
        reason = 'historical_parent_unconfirmed'
        related_checks = []
        if parent_verified:
            reason = 'historical_filing_match' if verified else 'historical_filing_unconfirmed'
            related_checks = [*_terms_checks(current[parent_key]['termsUrl'], parent_filing),
                              *ancestry.get(parent_key, ())]
        evidence = {'rowKey': row['rowKey'], 'parent': parent_evidence, 'historicalFiling': filing, 'reason': reason}
        decisions[row['rowKey']] = verified, ids, evidence, filing
        current[row['rowKey']] = row
        ancestry[row['rowKey']] = related_checks
        if not verified:
            pending.extend({'productId': product_id, 'matchEvidence': evidence} for product_id in ids)
        for candidate in row['candidates']:
            candidate = {**candidate, 'productIds': ids, 'matchEvidence': evidence,
                         'matchStatus': 'matched' if verified else 'ambiguous' if ids else 'unmatched'}
            if verified:
                _attach_terms_proofs(candidate, filing, row['termsUrl'], related_checks)
            resolved.append(candidate)
        failures.extend({**failure, 'productIds': ids, 'matchEvidence': evidence}
                        for failure in row['attachmentFailures'])
    return resolved, failures, pending


async def _parent_history_failure_scope(coverage, failure, rows, read_filing):
    if not coverage.entry.parent_history or coverage.parent is None or failure.parent != coverage.parent:
        return None
    parents = [row for row in rows if row.ref == coverage.parent]
    if len(parents) != 1 or parents[0].parent is not None or parents[0].version_status != 'current':
        return None
    chain = [parents[0]]
    references = {coverage.parent}
    children = defaultdict(list)
    for row in rows:
        children[row.parent].append(row)
    for row in chain:
        for child in children[row.ref]:
            if child.ref in references:
                return None
            references.add(child.ref)
            chain.append(child)

    names, codes, proof = set(), set(), []
    for row in chain:
        name = normalize_text(row.name)
        if not name:
            return None
        names.add(name)
        if row.version_status == 'unknown' and not row.attachments:
            continue  # A linked metadata row has no competing filing of its own.
        urls = [item.url for item in row.attachments if item.kind == 'clause' and item.status == 'available' and item.url]
        filing = await _probe_terms(urls, read_filing, {})
        if not _verified_terms(filing):
            return None
        codes.add(filing['normalized'])
        proof.append({'rowRef': asdict(row.ref), 'clauses': _terms_checks(urls[0], filing)})
    return {'names': sorted(names), 'filings': sorted(codes), 'filingProofs': proof}


async def resolve_catalog(catalog: CatalogResult, products, read_filing, *, writable_ids=None, name_key=None):
    """Resolve a walk against products of its trusted legal entity.

    Supply all same-name peers before projecting writable_ids. The compatibility
    candidates contain only formal documents. The complete catalog and materials
    receipts also retain unmatched and non-formal disclosures.
    """
    products = [product for product in products if name_key is None or normalize_text(product['name']) == name_key]
    writable_ids = {product['id'] for product in products} if writable_ids is None else set(writable_ids)
    product_ids = [product['id'] for product in products if product['id'] in writable_ids]
    filing_cache = {}

    async def cached_filing(url):
        if url not in filing_cache:
            filing_cache[url] = await read_filing(url)
        return filing_cache[url]

    complete_roots = catalog.full_scope and all(scope.complete for scope in catalog.coverage if scope.parent is None)
    failures, locations, pages, statuses = [], {}, [], []
    for coverage in catalog.coverage:
        for query, page in coverage.pages:
            page_read = (not page.failures or page.rows or page.reported_total is not None
                         or page.reported_pages is not None)
            if page_read:
                if page.source.url not in pages:
                    pages.append(page.source.url)
                if query.entry.sales_status and query.entry.sales_status not in statuses:
                    statuses.append(query.entry.sales_status)
            for row in page.rows:
                locations.setdefault(id(row), query)
                if row.parent is None and row.sales_status and row.sales_status not in statuses:
                    statuses.append(row.sales_status)
        for failure in coverage.failures:
            evidence = {'url': failure.url, 'code': failure.code, 'message': failure.message,
                        'catalogKey': failure.entry_key, 'pageIndex': failure.cursor,
                        'parentRef': asdict(failure.parent) if failure.parent else None,
                        'productIds': product_ids, 'details': dict(failure.details)}
            if products and complete_roots:
                scope = await _parent_history_failure_scope(coverage, failure, catalog.rows, cached_filing)
                if scope is not None:
                    evidence['identityScope'] = scope
                    evidence['productIds'] = [p['id'] for p in products if p['id'] in writable_ids
                                              and _failure_applies(evidence, normalize_text(p['name']),
                                                                   _association_code(p)[0])]
            failures.append(evidence)
    if (not catalog.complete and not failures and catalog.coverage
            and not all(scope.entry.scoped for scope in catalog.coverage)):
        failures.append({'code': 'incomplete_catalog_scope', 'message': '本轮查询未覆盖完整官网目录',
                         'url': catalog.coverage[0].entry.url, 'productIds': product_ids})

    # The reader merges equivalent disclosures; retain every occurrence from the
    # original pages, including source snapshots, instead of losing later locations.
    by_ref = defaultdict(list)
    for scope in catalog.coverage:
        for query, page in scope.pages:
            for index, observed in enumerate(page.rows):
                position = {'catalogKey': query.entry.key, 'cursor': query.cursor,
                            'rowIndex': observed.row_index if observed.row_index is not None else index,
                            'sourcePageUrl': observed.source.url,
                            'snapshotSha256': sha256(observed.source.snapshot.encode()).hexdigest()
                            if observed.source.snapshot is not None else None,
                            'parentRef': asdict(query.parent) if query.parent else None}
                by_ref[observed.ref].append((observed, position))
    occurrences = [{'rowRef': asdict(row.ref),
                    'positions': [position for observed, position in by_ref[row.ref]
                                  if observed._content() == row._content()]}
                   for row in catalog.rows]

    current, historical, materials = [], [], []
    current_materials = []
    row_names = set()
    for row in catalog.rows:
        location = locations[id(row)]
        identity_row = catalog_page_row(row, location, location.entry.sales_status)
        materials.extend(identity_row['materials'])
        if row.identity_role == 'navigation':
            row_names.add(identity_row['nameKey'])
            continue
        if row.parent is not None and row.version_status == 'unknown' and not row.attachments:
            continue  # An evidence-only child does not represent a competing product or version.
        row_names.add(identity_row['nameKey'])
        if row.version_status == 'historical':
            historical.append((identity_row, row.parent))
        elif row.parent is not None and row.version_status == 'current' and row.identity_role == 'material':
            current_materials.append((identity_row, row.parent.identity_key()))
        else:
            current.append(identity_row)

    current_by_key = {row['rowKey']: row for row in current}
    material_parents = {}
    for row, parent_key in current_materials:
        parent = current_by_key.get(parent_key)
        if parent is None or parent['nameKey'] != row['nameKey']:
            current.append(row)
            continue
        material_parents[row['rowKey']] = parent_key
        parent['termsUrls'].extend(url for url in row['termsUrls'] if url not in parent['termsUrls'])
        parent['termsUrl'] = next(iter(parent['termsUrls']), None)
        parent['candidates'].extend(row['candidates'])
        parent['attachmentFailures'].extend(row['attachmentFailures'])

    decisions = {}
    candidates, field_failures, pending = await resolve_official_rows(
        products, current, failures, cached_filing, decisions=decisions,
    )
    history, history_failures, history_pending = await _resolve_historical(
        historical, {row['rowKey']: row for row in current}, decisions, products, cached_filing, catalog.complete,
    )

    def project(items):
        return [projected for item in items
                if (projected := project_catalog_candidate(item, writable_ids))['productIds']]

    def pending_in_scope(items):
        return [item for item in items if item['productId'] in writable_ids]

    official = project([*candidates, *history])
    for material in materials:
        row_key = material['sourceRef']['rowVersionRef']
        decision = decisions.get(material_parents.get(row_key, row_key))
        matched, ids, evidence, _ = decision if decision else (False, [], None, None)
        material.update(productIds=[product_id for product_id in ids if product_id in writable_ids],
                        matchStatus='matched' if matched else 'ambiguous' if ids else 'unmatched',
                        matchEvidence=evidence)
    return {
        'coverageComplete': catalog.complete,
        'rowOccurrences': occurrences,
        'candidates': [item for item in official if is_acquirable_material(item)],
        'disclosureCandidates': official,
        'identityCandidates': [item for item in (*candidates, *history) if is_acquirable_material(item)],
        'searchedPages': pages,
        'searchedSalesStatuses': statuses,
        'searchedProductIds': product_ids if catalog.coverage and pages else [],
        'notFoundProductIds': [p['id'] for p in products
                               if catalog.complete and p['id'] in writable_ids and normalize_text(p['name']) not in row_names],
        'unsearchedProductIds': product_ids if not pages else [],
        'pageFailures': failures,
        'attachmentFailures': project(field_failures),
        'historicalAttachmentFailures': project(history_failures),
        'unconfirmedOfficialIdentities': pending_in_scope(pending),
        'historicalUnconfirmed': pending_in_scope(history_pending),
        'materials': materials,
    }
