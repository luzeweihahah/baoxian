"""Collect and verify one company's public catalog in an isolated local directory.

Run with an adapter factory accepting CompanyHttpGateway and a dedicated
directory per company and capture. Resume an interrupted capture with the
same arguments. Use one writer per directory. Read verifies the saved
capture offline. Exit codes: 0 complete, 1 coverage gaps, 2 command error.
"""

import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

import httpx
from pypdfium2 import PdfDocument, PdfiumError

from .company_gateway import CompanyHttpGateway
from .downloader import CASH_VALUE_TABLE_MAX_BYTES, download_material, download_official_material, material_max_bytes
from .material_archive import read_pdf_members
from .official_catalog import CatalogReader
from .settings import DEFAULTS


_SCHEMA = 'official-catalog-acceptance-v1'
_SHA256 = re.compile(r'[0-9a-f]{64}')


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')


def _load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temporary.replace(path)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)


def _file_digest(path):
    digest = sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _matches(path, digest, size=None):
    try:
        return (size is None or path.stat().st_size == size) and _file_digest(path) == digest
    except OSError:
        return False


def _source_record(source, directory, snapshots):
    evidence = {
        'url': source.url, 'text': source.text, 'snapshot_kind': source.snapshot_kind, 'snapshot': None,
    }
    if source.snapshot is not None:
        data = source.snapshot.encode('utf-8')
        digest = sha256(data).hexdigest()
        if digest not in snapshots:
            relative = f'snapshots/{digest}.txt'
            snapshots[digest] = {'sha256': digest, 'path': relative}
            if not _matches(directory / relative, digest):
                _write(directory / relative, data)
        evidence['snapshot'] = snapshots[digest]
    return evidence


def _manifest(result, binding, directory):
    catalogs, references, snapshots = [], {}, {}
    for catalog in result.coverage:
        pages = []
        for query, page in catalog.pages:
            rows = []
            for row in page.rows:
                row_source = _source_record(row.source, directory, snapshots)
                attachments = []
                for attachment in row.attachments:
                    reference = asdict(attachment.ref_for(row.ref))
                    value = asdict(attachment)
                    key = sha256(_json_bytes([reference, value])).hexdigest()
                    if key not in references:
                        references[key] = {'id': key, 'reference': reference, 'attachment': value, 'sources': []}
                    references[key]['sources'].append({
                        'catalog': len(catalogs), 'page': len(pages), 'row': len(rows),
                        'source': row_source,
                    })
                    attachments.append(key)
                rows.append({
                    'ref': asdict(row.ref), 'name': row.name, 'source': row_source,
                    'parent': asdict(row.parent) if row.parent else None,
                    'row_index': row.row_index, 'version_status': row.version_status,
                    'version_evidence': row.version_evidence, 'attachments': attachments,
                })
            pages.append({
                'query': asdict(query), 'source': _source_record(page.source, directory, snapshots),
                'rows': rows, 'child_queries': [asdict(child) for child in page.child_queries],
                'next_cursor': page.next_cursor, 'observed_cursor': page.observed_cursor,
                'reported_total': page.reported_total, 'reported_pages': page.reported_pages,
                'observed_count': page.observed_count, 'failures': [asdict(failure) for failure in page.failures],
            })
        catalogs.append({
            'entry': asdict(catalog.entry), 'parent': asdict(catalog.parent) if catalog.parent else None,
            'complete': catalog.complete, 'terminal': catalog.terminal, 'pages': pages,
            'observed_rows': catalog.observed_rows, 'reported_total': catalog.reported_total,
            'reported_pages': catalog.reported_pages, 'failures': [asdict(failure) for failure in catalog.failures],
        })
    manifest = {
        'schema': _SCHEMA, 'binding': binding, 'observedAt': datetime.now(timezone.utc).isoformat(),
        'catalogComplete': result.complete,
        'coverage': catalogs, 'snapshots': list(snapshots.values()), 'references': list(references.values()),
    }
    return {**manifest, 'sha256': sha256(_json_bytes(manifest)).hexdigest()}


def _load_manifest(directory):
    manifest = _load(directory / 'manifest.json')
    if not isinstance(manifest, dict) or manifest.get('schema') != _SCHEMA:
        raise ValueError('不支持的验收清单格式')
    digest = manifest.pop('sha256', None)
    if digest != sha256(_json_bytes(manifest)).hexdigest():
        raise ValueError('验收清单 SHA-256 校验失败')
    return {**manifest, 'sha256': digest}


def _snapshot_gaps(directory, manifest):
    return [item['path'] for item in manifest['snapshots']
            if item['path'] != f"snapshots/{item['sha256']}.txt"
            or not _SHA256.fullmatch(item['sha256'])
            or not _matches(directory / item['path'], item['sha256'])]


def _receipt_path(directory, reference):
    return directory / 'receipts' / f"{reference['id']}.json"


def _load_receipt(directory, reference):
    try:
        receipt = _load(_receipt_path(directory, reference))
    except (FileNotFoundError, ValueError):
        return None
    if (isinstance(receipt, dict) and receipt.get('status') in ('verified', 'empty', 'unresolved')
            and all(receipt.get(field) == reference[field] for field in ('id', 'reference', 'attachment'))):
        return receipt
    return None


def _verified(directory, original, checked):
    if not isinstance(original, dict):
        return False
    if original.get('format') == 'zip_members':
        digest, size, members = original.get('sha256'), original.get('sizeBytes'), original.get('members')
        return (isinstance(digest, str) and bool(_SHA256.fullmatch(digest))
                and type(size) is int and 0 < size <= CASH_VALUE_TABLE_MAX_BYTES
                and isinstance(members, list) and bool(members)
                and all(_verified_file(directory, member, checked, 'pdf') for member in members))
    if original.get('format') == 'zip':
        members = original.get('members')
        if not (isinstance(members, list) and members and _verified_file(directory, original, checked, 'zip')
                and original['sizeBytes'] <= CASH_VALUE_TABLE_MAX_BYTES
                and all(_verified_file(directory, member, checked, 'pdf') for member in members)):
            return False
        key = 'archive_members', original['sha256']
        if key not in checked:
            unpacked, issues = read_pdf_members((directory / original['path']).read_bytes(), CASH_VALUE_TABLE_MAX_BYTES)
            checked[key] = [member.metadata() for member in unpacked] if not issues else None
        fields = ('entryIndex', 'name', 'sha256', 'sizeBytes', 'pages')
        return checked[key] == [{field: member.get(field) for field in fields} for member in members]
    return _verified_file(directory, original, checked, 'pdf')


def _verified_file(directory, original, checked, extension):
    if not isinstance(original, dict):
        return False
    digest = original.get('sha256')
    size = original.get('sizeBytes')
    if (not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or original.get('path') != f'originals/{digest}.{extension}' or type(size) is not int or size <= 0):
        return False
    key = digest, size, extension
    if key not in checked:
        checked[key] = _matches(directory / original['path'], digest, size)
    return checked[key]


def _largest_original_size(original):
    return max([original['sizeBytes'], *(member['sizeBytes'] for member in original.get('members', ()))])


def _disposition(attachment):
    status, url = attachment['status'], attachment['url']
    if status == 'empty':
        return 'empty'
    if status != 'available':
        return 'unresolved'
    try:
        parsed = httpx.URL(url or '')
        if parsed.scheme in ('http', 'https') and parsed.host:
            return 'download'
    except httpx.InvalidURL:
        pass
    return 'unresolved'


def _report(directory, manifest):
    checked = {}
    counts = Counter()
    kinds = {}
    unresolved = []
    for reference in manifest['references']:
        receipt = _load_receipt(directory, reference)
        attachment = reference['attachment']
        kind_counts = kinds.setdefault(attachment['kind'], dict.fromkeys(('verified', 'empty', 'unresolved'), 0))
        disposition = _disposition(attachment)
        reason = 'receipt_missing'
        if receipt and receipt.get('sources') != reference['sources']:
            reason = 'receipt_source_mismatch'
        elif receipt and receipt['status'] == 'verified' and disposition == 'download':
            original = receipt.get('original')
            if _verified(directory, original, checked) and _largest_original_size(original) <= material_max_bytes(attachment['kind']):
                counts['verified'] += 1
                kind_counts['verified'] += 1
                continue
            reason = 'original_unverified'
        elif receipt and receipt['status'] == 'empty' and disposition == 'empty':
            counts['empty'] += 1
            kind_counts['empty'] += 1
            continue
        elif receipt:
            reason = receipt.get('reason', 'receipt_unverified')
        unresolved.append({'id': reference['id'], 'reason': reason,
                           'receipt': _receipt_path(directory, reference).relative_to(directory).as_posix()})
        kind_counts['unresolved'] += 1
    gaps = _snapshot_gaps(directory, manifest)
    catalog_complete = manifest['catalogComplete'] and not gaps
    return {
        'schema': _SCHEMA, 'binding': manifest['binding'], 'manifest': 'manifest.json',
        'manifestSha256': manifest['sha256'], 'observedAt': manifest['observedAt'],
        'catalogComplete': catalog_complete, 'snapshotGaps': gaps,
        'coverage': [{**{key: catalog[key] for key in ('entry', 'parent', 'terminal', 'complete',
                                                       'observed_rows', 'reported_total', 'reported_pages', 'failures')},
                      'observed_pages': len(catalog['pages'])} for catalog in manifest['coverage']],
        'counts': {'verified': counts['verified'], 'empty': counts['empty'], 'unresolved': len(unresolved)},
        'countsByKind': kinds, 'unresolved': unresolved, 'complete': catalog_complete and not unresolved,
    }


async def _download_original(gateway, url, kind, directory, checked, settings):
    async def download(source_url, **options):
        await gateway.wait_for_domain(httpx.URL(source_url).host, settings['domainIntervalMs'])
        return await download_official_material(source_url, client=gateway.client, **options)

    downloaded = await download_material(
        download, url, material_type=kind, retry_attempts=settings['retryAttempts'],
        request_timeout_ms=settings['requestTimeoutMs'],
    )
    if not downloaded['ok']:
        return {key: value for key, value in downloaded.items() if key != 'ok'}
    body = downloaded['body']
    if downloaded.get('format') == 'zip':
        members, issues = await asyncio.to_thread(read_pdf_members, body, material_max_bytes(kind))
        archive = {'format': 'zip_members', 'sha256': sha256(body).hexdigest(), 'sizeBytes': len(body),
                   'finalUrl': downloaded['finalUrl'], 'members': [
                       {**_save_pdf(directory, checked, {**downloaded, 'body': member.body,
                                                         'contentType': 'application/pdf'}), **member.metadata()}
                       for member in members
                   ]}
        if issues:
            return {'reason': 'archive_incomplete', 'archive': archive, 'archiveIssues': issues}
        return {'original': archive}
    try:
        with PdfDocument(body) as pdf:
            if not len(pdf):
                return {'reason': 'unreadable_pdf', 'message': 'PDF 无可读页面'}
    except PdfiumError as error:
        return {'reason': 'unreadable_pdf', 'message': str(error)}
    return {'original': _save_pdf(directory, checked, downloaded)}


def _save_pdf(directory, checked, downloaded):
    body = downloaded['body']
    digest = sha256(body).hexdigest()
    original = {
        'sha256': digest, 'sizeBytes': len(body), 'path': f'originals/{digest}.pdf',
        'finalUrl': downloaded['finalUrl'], 'contentType': downloaded['contentType'],
        'downloadedAt': datetime.now(timezone.utc).isoformat(),
    }
    if not _verified_file(directory, original, checked, 'pdf'):
        _write(directory / original['path'], body)
        checked[digest, len(body), 'pdf'] = True
    return original


def _save_receipt(directory, reference, result):
    path = _receipt_path(directory, reference)
    payload = _json_bytes({**reference, **result})
    if not path.exists() or path.read_bytes() != payload:
        _write(path, payload)


async def _acquire(directory, manifest, gateway, settings):
    by_url = {}
    checked = {}
    for reference in manifest['references']:
        attachment = reference['attachment']
        disposition = _disposition(attachment)
        if disposition == 'download':
            by_url.setdefault(attachment['url'], []).append(reference)
        elif disposition == 'empty':
            _save_receipt(directory, reference, {'status': 'empty'})
        else:
            reason = attachment['status'] if attachment['status'] != 'available' else 'invalid_url'
            _save_receipt(directory, reference, {'status': 'unresolved', 'reason': reason})

    for url, references in by_url.items():
        kind = max((ref['attachment']['kind'] for ref in references), key=material_max_bytes)
        existing = [_load_receipt(directory, ref) for ref in references]
        original = next((receipt['original'] for receipt in existing
                         if receipt and receipt['status'] == 'verified'
                         and _verified(directory, receipt.get('original'), checked)), None)
        result = {'original': original} if original else await _download_original(
            gateway, url, kind, directory, checked, settings,
        )
        for reference in references:
            maximum = material_max_bytes(reference['attachment']['kind'])
            original = result.get('original')
            if original and _largest_original_size(original) > maximum:
                receipt = {'status': 'unresolved', 'reason': 'too_large', 'maxBytes': maximum,
                           'receivedBytes': _largest_original_size(original)}
            else:
                receipt = {'status': 'verified' if original else 'unresolved', **result}
                if receipt.get('reason') == 'too_large':
                    receipt['maxBytes'] = maximum
            _save_receipt(directory, reference, receipt)


def _factory(spec):
    module, separator, name = spec.partition(':')
    if not separator or not module or not name:
        raise ValueError('--adapter 需要 module:factory，工厂接收 CompanyHttpGateway')
    return getattr(import_module(module), name)


async def _run(args, adapter_factory, transport):
    binding = {'company': args.company, 'adapter': args.adapter, 'pageSize': args.page_size}
    try:
        manifest = _load_manifest(args.directory)
    except FileNotFoundError:
        manifest = None
    if manifest and manifest['binding'] != binding:
        raise ValueError('验收目录已绑定其他保司、adapter 或分页大小，请使用独立目录')

    settings = {'domainIntervalMs': args.interval_ms, 'requestTimeoutMs': args.timeout_ms, 'retryAttempts': args.attempts}
    next_request = {}

    async def wait_for_domain(host, interval_ms):
        loop = asyncio.get_running_loop()
        # Requests are sequential. Share the domain throttle across catalog reads and every download attempt.
        host = host.lower().split(':', 1)[0]
        await asyncio.sleep(max(0, next_request.get(host, 0) - loop.time()))
        next_request[host] = loop.time() + interval_ms / 1000

    async with httpx.AsyncClient(transport=transport) as client:
        gateway = CompanyHttpGateway(client, lambda: settings, wait_for_domain)
        if not manifest or not manifest['catalogComplete'] or _snapshot_gaps(args.directory, manifest):
            adapter = (adapter_factory or _factory(args.adapter))(gateway)
            result = await CatalogReader(adapter).walk(page_size=args.page_size)
            manifest = _manifest(result, binding, args.directory)
            _write(args.directory / 'manifest.json', _json_bytes(manifest))
        await _acquire(args.directory, manifest, gateway, settings)
    report = _report(args.directory, manifest)
    _write(args.directory / 'report.json', _json_bytes(report))
    return report


def read_catalog_report(directory: Path):
    """Verify and summarize an existing capture without acquisition or writes."""
    return _report(directory, _load_manifest(directory))


def main(argv=None, *, adapter_factory=None, transport=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    run = actions.add_parser('run', help='Collect or resume a local acceptance run')
    run.add_argument('directory', type=Path)
    run.add_argument('--company', required=True, help='Trusted company identifier, used to bind the evidence directory')
    run.add_argument('--adapter', required=True, help='module:factory accepting the HTTP gateway')
    run.add_argument('--page-size', type=int, default=100)
    run.add_argument('--interval-ms', type=int, default=DEFAULTS['domainIntervalMs'])
    run.add_argument('--timeout-ms', type=int, default=DEFAULTS['requestTimeoutMs'])
    run.add_argument('--attempts', type=int, default=DEFAULTS['retryAttempts'])
    read = actions.add_parser('read', help='Recompute coverage and verify originals offline')
    read.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'run':
            if min(args.page_size, args.timeout_ms, args.attempts) < 1 or args.interval_ms < 0:
                raise ValueError('页大小、超时与重试次数须大于零，访问间隔须为非负数')
            report = asyncio.run(_run(args, adapter_factory, transport))
        else:
            report = read_catalog_report(args.directory)
    except (OSError, ValueError, ImportError, AttributeError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report['complete'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
