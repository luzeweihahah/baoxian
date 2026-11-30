"""Resolve rows from a single legal entity's catalog against its association index."""

from collections import Counter, defaultdict

from .company_adapter import normalize_text


def row_terms_proof(candidate):
    if candidate.get('matchStatus') == 'matched' and candidate.get('rowTerms'):
        return candidate['matchEvidence']['rowKey'], candidate['rowTerms']['sha256']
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


async def resolve_official_rows(products, rows, failures, read_filing):
    products_by_name, rows_by_name = defaultdict(list), defaultdict(list)
    for product in products:
        products_by_name[normalize_text(product['name'])].append(product)
    for row in rows:
        rows_by_name[row['nameKey']].append(row)

    probes, resolved, attachment_failures = {}, [], []
    confirmed_ids, unconfirmed = set(), []
    for name, alternatives in rows_by_name.items():
        identities = products_by_name[name]
        association = [_association_code(product) for product in identities]
        lookup_needed = not failures and any(code for code, _ in association)
        official = []
        for row in alternatives:
            url = row['termsUrl']
            if lookup_needed and url:
                if url not in probes:
                    probes[url] = await read_filing(url)
                filing = probes[url]
            else:
                filing = {'status': 'missing' if not url else 'not_read'}
            official.append(filing)
        codes = [filing.get('normalized') if filing.get('status') == 'homepage_only' else None
                 for filing in official]
        occurrences = Counter(codes)
        association_counts = Counter(code for code, _ in association)
        unresolved_ids = [product['id'] for product, (code, _) in zip(identities, association)
                          if not code or occurrences[code] != 1 or association_counts[code] != 1]
        evidence = {
            'association': [{'productId': product['id'], 'code': code, 'reason': reason,
                             'records': product.get('filingEvidence', [])}
                            for product, (code, reason) in zip(identities, association)],
            'official': [{'rowKey': row['rowKey'], 'sourceRef': row['sourceRef'], 'termsUrl': row['termsUrl'],
                          'filing': filing} for row, filing in zip(alternatives, official)],
            'catalogFailures': failures,
        }
        for row, code, filing in zip(alternatives, codes, official):
            matches = [product['id'] for product, (expected, _) in zip(identities, association)
                       if code and expected == code]
            product_ids = [product['id'] for product in identities]
            if failures:
                reason = 'incomplete_catalog'
            elif len(identities) == len(alternatives) == 1 and association[0][1] == 'association_filing_missing':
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
            for candidate in row['candidates']:
                candidate = {**candidate, 'productIds': product_ids, 'matchEvidence': match_evidence,
                             'matchStatus': 'matched' if matched else 'ambiguous' if product_ids else 'unmatched'}
                if reason == 'exact_filing_match':
                    candidate['rowTerms'] = {'url': row['termsUrl'], 'sha256': filing['homepage']['sha256']}
                    if candidate['type'] == 'clause':
                        candidate['expectedSha256'] = candidate['rowTerms']['sha256']
                resolved.append(candidate)
            attachment_failures.extend({**failure, 'productIds': product_ids, 'matchEvidence': match_evidence}
                                       for failure in row.get('attachmentFailures', []))
    return resolved, attachment_failures, [
        item for item in unconfirmed if item['productId'] not in confirmed_ids
    ]
