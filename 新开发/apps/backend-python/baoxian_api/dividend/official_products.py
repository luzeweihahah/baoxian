"""Resolve official product names against retained disclosures for one legal entity."""

from difflib import SequenceMatcher

from ..company_adapter import normalize_text
from .aia import RATES_URL
from .chinalife import CATALOG_KEY, RATES_KEY, _official_url
from .queries import _source, dividend_blocks, dividend_snapshots, snapshot_kind


def _option_key(kind, name, code):
    # A China Life code identifies an option across report years. AIA product
    # options have no code and retain their literal query name as identity.
    return kind, code or name


def _evidence(snapshot, locator):
    evidence = _source(snapshot)
    evidence['query_key'] = evidence.pop('query_name')
    return dict(evidence, locator=locator)


def resolve_official_product(store, company_id, name, snapshot_id):
    current = dividend_snapshots(store, company_id)
    selected = current if snapshot_id is None else dividend_snapshots(store, company_id, snapshot_id)
    evidence_snapshots = {item['id']: item for item in [*current, *selected]}
    options = {}

    def add_option(kind, option_name, code, evidence):
        key = _option_key(kind, option_name, code), option_name
        option = options.setdefault(key, dict(official_product_name=option_name, product_code=code, evidence=[]))
        option['evidence'].append(evidence)

    associations_by_snapshot = {}
    catalog_ids = set()
    for source, association, _, _ in dividend_blocks(evidence_snapshots.values(), company_id):
        if association['scope'] != 'product':
            continue
        kind, url = snapshot_kind(source), source['source']['url']
        if not (_official_url(url) if kind == RATES_KEY else url == RATES_URL):
            continue
        option_name = association['productName']
        code = association.get('officialProductCode')
        key = _option_key(kind, option_name, code)
        associations_by_snapshot.setdefault(source['snapshot_id'], []).append((key, association))
        snapshot = evidence_snapshots[source['snapshot_id']]
        if kind == RATES_KEY and source['source'].get('catalogSnapshotId') is not None:
            catalog_ids.add(source['source']['catalogSnapshotId'])
        add_option(kind, option_name, code, _evidence(snapshot, association['locator']))

    for catalog_id in sorted(catalog_ids - evidence_snapshots.keys()):
        for catalog in dividend_snapshots(store, company_id, catalog_id):
            evidence_snapshots[catalog['id']] = catalog
    for catalog in evidence_snapshots.values():
        if snapshot_kind(catalog) != CATALOG_KEY or not _official_url(catalog['source']['url']):
            continue
        for option in catalog['rows']:
            add_option(RATES_KEY, option['product_name'], option['product_code'],
                       _evidence(catalog, option['locator']))

    normalized = normalize_text(name)
    exact, nearby = [], []
    for (key, option_name), candidate in options.items():
        label = normalize_text(option_name)
        if label == normalized:
            exact.append((key, candidate))
        elif (normalized in label or label in normalized
              or SequenceMatcher(None, normalized, label).ratio() >= .8):
            nearby.append(candidate)
    keys = {key for key, _ in exact}
    status = 'matched' if len(keys) == 1 else 'ambiguous' if keys else 'unmatched'
    match = dict(official_product_name=name, status=status,
                 candidates=[candidate for _, candidate in exact] if exact else nearby)
    if status != 'matched':
        return match, []

    chosen, = keys
    snapshots = []
    for snapshot in selected:
        associations = [association for key, association in associations_by_snapshot.get(snapshot['id'], ())
                        if key == chosen and normalize_text(association['productName']) == normalized]
        if associations:
            snapshots.append(dict(snapshot, association=associations))
    return match, snapshots
