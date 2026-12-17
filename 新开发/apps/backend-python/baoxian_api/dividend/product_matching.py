"""Associate a historical dividend disclosure with local product identities."""

import re
from dataclasses import asdict

from ..association_detail import normalize_filing_number
from ..company_adapter import normalize_text
from ..official_catalog import CatalogResult
from ..official_identity import _association_code, _verified_terms, catalog_product


_MEMBER_LIST_PREFIX = re.compile(r'^(?:本系列)?(?:包括|包含|涵盖|产品名单|系列产品)\s*[：:]\s*')
_MEMBER_SEPARATOR = re.compile(r'[、；;\r\n]+')
_QUALIFIED_REMARK = re.compile(r'[：:]|不(?:包括|包含|涵盖|含|适用)|除外|仅适用')


def _series_members(remark):
    # Accept a plain list of full names. Keep prose and unknown names in the receipt.
    names = _MEMBER_LIST_PREFIX.sub('', remark.strip()).rstrip('。')
    if _QUALIFIED_REMARK.search(names):
        return []
    return [{'productName': name.strip()} for name in _MEMBER_SEPARATOR.split(names) if name.strip()]


def _catalog_rows(catalog, terms_evidence):
    if catalog is None:
        return []
    sales_statuses = {scope.entry.key: scope.entry.sales_status for scope in catalog.coverage}
    rows = []
    for row in catalog.rows:
        if row.identity_role != 'product':
            continue
        urls = dict.fromkeys(attachment.url for attachment in row.attachments
                             if attachment.kind == 'clause' and attachment.status == 'available' and attachment.url)
        terms = [{'url': url, 'filing': terms_evidence.get(url)} for url in urls]
        receipts = [term['filing'] for term in terms if term['filing']]
        verified_receipts = [filing for filing in receipts if _verified_terms(filing)]
        codes = {filing['normalized'] for filing in verified_receipts}
        verified = len(codes) == 1 and len(verified_receipts) == len(terms)
        code = next(iter(codes)) if verified else None
        clauses = sorted({normalize_text(filing['clauseNumber']) for filing in verified_receipts
                          if code and filing.get('clauseNumber')})
        sales = row.sales_status or sales_statuses.get(row.ref.catalog_key)
        key = row.ref.identity_key()
        group = (row.equivalence_key, normalize_text(row.name), sales, tuple(sorted(urls))) if (
            row.equivalence_key and urls and row.version_status == 'current') else key
        rows.append({'rowKey': key, 'name': row.name, 'sourceUrl': row.source.url, 'rowIndex': row.row_index,
                     'salesStatus': sales, 'versionStatus': row.version_status, 'identityGroup': group,
                     'filingNumber': code, 'clauseNumbers': clauses, 'terms': terms,
                     'termsConflict': len(codes) > 1 or any(filing.get('status') == 'conflict' for filing in receipts)})
    return rows


def _match_member(reference, products, rows, catalog_complete):
    name = reference['productName']
    name_key = normalize_text(name)
    raw_filing = reference.get('filingNumber')
    expected_filing = normalize_filing_number(raw_filing)
    raw_clause = reference.get('clauseNumber')
    clause = normalize_text(raw_clause) if raw_clause else None
    named_rows = [row for row in rows if name_key and normalize_text(row['name']) == name_key]
    named_keys = {row['rowKey'] for row in named_rows}
    version_count = len({row['identityGroup'] for row in named_rows})
    relevant_rows = [row for row in rows if row['rowKey'] in named_keys
                     or (expected_filing and row['filingNumber'] == expected_filing)
                     or (clause and clause in row['clauseNumbers'])]
    clause_codes = {row['filingNumber'] for row in relevant_rows if clause in row['clauseNumbers']}
    if not expected_filing and not clause and version_count == 1:
        inferred_filing = named_rows[0]['filingNumber']
    else:
        inferred_filing = None
    candidate_codes = {expected_filing, inferred_filing, *clause_codes} - {None}
    candidates = []
    for product, code, issue in products:
        name_match = bool(name_key and normalize_text(product['name']) == name_key)
        if name_match or code in candidate_codes:
            candidates.append({'productId': product['id'], 'name': product['name'],
                               'salesStatus': product['salesStatus'], 'nameMatch': name_match,
                               'filingNumber': code, 'filingIssue': issue,
                               'filingEvidence': product.get('filingEvidence', [])})

    selected_filing = expected_filing or inferred_filing
    if clause and len(clause_codes) == 1:
        selected_filing = next(iter(clause_codes))
    eligible = [item for item in candidates if selected_filing and item['filingNumber'] == selected_filing]

    if raw_filing and expected_filing is None:
        reason = 'invalid_filing_number'
    elif raw_clause and not clause:
        reason = 'invalid_clause_number'
    elif clause and (len(clause_codes) != 1 or (expected_filing and expected_filing != selected_filing)):
        reason = 'clause_unconfirmed'
    elif not candidates:
        reason = 'no_local_match'
    elif (expected_filing or clause) and len(eligible) == 1:
        reason = 'exact_clause_match' if clause else 'exact_filing_match'
    elif expected_filing or clause:
        reason = 'multiple_filing_matches' if eligible else 'filing_unconfirmed'
    elif not catalog_complete:
        reason = 'incomplete_catalog' if catalog_complete is False else 'catalog_missing'
    elif not named_rows:
        reason = 'catalog_name_missing'
    elif version_count > 1:
        reason = 'multiple_catalog_versions'
    elif any(row['termsConflict'] for row in named_rows):
        reason = 'catalog_terms_conflict'
    elif len(candidates) > 1:
        reason = 'multiple_local_versions'
    elif inferred_filing and len(eligible) == 1:
        reason = 'catalog_filing_match'
    elif inferred_filing or candidates[0]['filingIssue'] != 'association_filing_missing':
        reason = 'filing_unconfirmed'
    elif named_rows[0]['versionStatus'] == 'historical':
        reason = 'historical_version_unconfirmed'
    else:
        eligible, reason = candidates, 'unique_name'

    matched = reason in ('unique_name', 'exact_filing_match', 'exact_clause_match', 'catalog_filing_match')
    status = 'matched' if matched else 'unmatched' if reason == 'no_local_match' else 'ambiguous'
    return {'name': name, 'filingNumber': raw_filing, 'clauseNumber': raw_clause, 'status': status,
            'reason': reason, 'candidates': candidates, 'catalogRows': relevant_rows,
            'productIds': [item['productId'] for item in eligible] if matched else []}


def match_dividend_product(disclosure, products, *, company_id, catalog: CatalogResult | None = None,
                           terms_evidence=None):
    """Return a read-only association receipt for one trusted company's disclosure.

    Pass that company's CatalogReader result and pre-read official_identity term receipts,
    keyed by clause URL. A receipt may include a clauseNumber transcribed from that same
    attested original. Supply local catalog products with explicit companyId provenance.
    Input uses productName and sourceUrl, with optional filingNumber and clauseNumber.
    For a series, pass seriesRemark and optionally seriesMembers, explicit productName
    references transcribed from the remark with any member-specific version identifiers.
    The caller retains the single disclosure and uses productIds as its confirmed links.
    """
    name = disclosure['productName']
    remark = disclosure.get('seriesRemark')
    explicit_members = disclosure.get('seriesMembers')
    series = disclosure.get('isSeries', '系列' in name or explicit_members is not None)
    complete = catalog.complete if catalog is not None else None
    result = {'companyId': disclosure['companyId'], 'productName': name, 'sourceUrl': disclosure['sourceUrl'],
              'scope': 'series' if series else 'product', 'seriesRemark': remark, 'catalogComplete': complete,
              'catalogFailures': [], 'members': [], 'productIds': []}
    if disclosure['companyId'] != company_id or company_id is None:
        return {**result, 'status': 'rejected', 'reason': 'company_mismatch'}
    if catalog is not None:
        result['catalogFailures'] = [asdict(failure) for failure in catalog.failures]

    if series:
        references = explicit_members if explicit_members is not None else _series_members(remark or '')
        if not references or not remark:
            return {**result, 'status': 'ambiguous', 'reason': 'series_members_missing'}
    else:
        references = [disclosure]
    scoped = [catalog_product(product) for product in products if product.get('companyId') == company_id]
    identities = [(product, *_association_code(product)) for product in scoped]
    rows = _catalog_rows(catalog, terms_evidence or {})
    members = [_match_member(reference, identities, rows, complete) for reference in references]
    result['members'] = members
    result['productIds'] = list(dict.fromkeys(product_id for member in members for product_id in member['productIds']))
    if not series:
        return {**result, 'status': members[0]['status'], 'reason': members[0]['reason']}
    if all(member['status'] == 'matched' for member in members):
        return {**result, 'status': 'matched', 'reason': 'series_members_matched'}
    if result['productIds']:
        return {**result, 'status': 'partial', 'reason': 'series_members_unresolved'}
    status = 'ambiguous' if any(member['status'] == 'ambiguous' for member in members) else 'unmatched'
    return {**result, 'status': status, 'reason': 'series_members_unresolved'}
