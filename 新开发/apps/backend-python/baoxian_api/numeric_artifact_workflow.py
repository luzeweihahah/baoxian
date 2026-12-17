"""Publish and read validated numeric table artifacts."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from .agent_runtime.numeric_tables import normalize_layout
from .documents import DocumentService
from .numeric_artifacts import NumericTableArtifactRepository
from .numeric_contract import canonical_json, layout_snapshot, numeric_source_from_handoff
from .numeric_contract import digest
from .agent_runtime.numeric_table_model import require_numeric_v2, iter_observations, observation_count
from .storage import MinioStorage


def _normalize(snapshot, bindings):
    return normalize_layout(snapshot.layout, revision_id=snapshot.sha256,
                            segments=bindings['segments'], unresolved=bindings.get('unresolved', ()))


def read_received_numeric(source, body):
    """Read exact bytes using a caller-owned acceptance receipt, without new acceptance.

    This is an offline consumer, not a publication/trust boundary. The receiving
    workflow owns source/product authorization and the original matrix review.
    """
    if digest(body) != source.get('payload_sha256'):
        raise ValueError('numeric_payload_digest_mismatch')
    payload = json.loads(body)
    result = require_numeric_v2(payload.get('result', payload))
    if (any(type(source.get(key)) is not int or source[key] < 1 for key in ('product_id', 'document_id'))
            or source.get('source_sha256') != result['source_sha256']
            or source.get('layout_revision_id') != result['version_id']
            or source.get('layout_version') != 'mapping-input-v1'
            or source.get('document_version_id', result['document_version_id']) != result['document_version_id']):
        raise ValueError('numeric_snapshot_mismatch')
    return {'source': dict(source), 'result': result}


def numeric_page(record, segment, *, conditions=None, offset=0, limit=20):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('invalid_numeric_query')
    result = require_numeric_v2(record['result'])
    metadata = next((item for item in result['segments'] if item['id'] == segment), None)
    if metadata is None:
        raise ValueError('unknown_numeric_segment')
    page = list(iter_observations(result, segment, conditions=conditions, offset=offset, limit=limit))
    return dict(view='numeric-cell-page', source=record['source'], artifact_id=record.get('artifact_id'),
                segment={key: metadata[key] for key in ('id', 'conditions', 'measure', 'evidence')},
                segment_cell_count=observation_count(result, segment), observations=page,
                offset=offset, next_offset=offset + len(page) if len(page) == limit else None)


async def normalize_handoff(repository, handoff, product_id, layout_body, bindings):
    """Trust the upstream original receipt and accept the supplied layout bytes once."""
    snapshot = layout_snapshot(layout_body)
    source = numeric_source_from_handoff(handoff, product_id, layout_body, snapshot.sha256, snapshot=snapshot)
    return await repository.save(source, layout_body, _normalize(snapshot, bindings), snapshot=snapshot)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    publish = commands.add_parser('publish')
    publish.add_argument('source', type=Path, help='Trusted JSON manifest of product, document and layout identity')
    publish.add_argument('layout', type=Path, help='Exact input layout JSON bytes')
    publish.add_argument('result', type=Path, help='Normalized payload or local task result envelope')
    publish.add_argument('--handoff-product-id', type=int, help='Use a direct upstream handoff as source')
    normalize = commands.add_parser('normalize-handoff')
    normalize.add_argument('product_id', type=int)
    for field in ('handoff', 'layout', 'bindings'):
        normalize.add_argument(field, type=Path)
    local = commands.add_parser('normalize-layout', help='Build a numeric table locally from saved layout and bindings')
    for field in ('layout', 'bindings', 'output'):
        local.add_argument(field, type=Path)
    read = commands.add_parser('read')
    read.add_argument('product_id', type=int)
    read.add_argument('artifact_id', type=int)
    read.add_argument('--include-layout', action='store_true')
    read_file = commands.add_parser('read-file', help='Consume a received v2 file with its accepted source receipt')
    read_file.add_argument('source', type=Path)
    read_file.add_argument('result', type=Path)
    for consumer in (read, read_file):
        consumer.add_argument('--segment')
        consumer.add_argument('--conditions', type=json.loads, default={})
        consumer.add_argument('--offset', type=int, default=0)
        consumer.add_argument('--limit', type=int, default=20)
    args = parser.parse_args(argv)

    if args.command == 'normalize-layout':
        result = _normalize(layout_snapshot(args.layout.read_bytes()), json.loads(args.bindings.read_bytes()))
        with args.output.open('xb') as output:
            output.write(canonical_json(result))
        return 0

    if args.command == 'read-file':
        record = read_received_numeric(json.loads(args.source.read_bytes()), args.result.read_bytes())
        output = numeric_page(record, args.segment, conditions=args.conditions, offset=args.offset,
                              limit=args.limit) if args.segment else record
        print(json.dumps(output, ensure_ascii=True, allow_nan=False))
        return 0

    database = os.environ.get('DATABASE_URL')
    if not database:
        parser.error('DATABASE_URL is required')
    storage = MinioStorage(
        os.environ.get('MINIO_ENDPOINT', '127.0.0.1'), int(os.environ.get('MINIO_PORT', '9000')),
        os.environ.get('MINIO_USE_SSL', 'false') == 'true', os.environ.get('MINIO_ACCESS_KEY', 'baoxian'),
        os.environ.get('MINIO_SECRET_KEY', 'baoxian_minio_dev'), os.environ.get('MINIO_BUCKET', 'baoxian-documents'),
    )
    repository = NumericTableArtifactRepository(DocumentService(
        database, os.environ.get('CRAWL_DATABASE_URL', database), storage,
    ))
    if args.command == 'normalize-handoff':
        artifact_id = asyncio.run(normalize_handoff(
            repository, json.loads(args.handoff.read_bytes()), args.product_id,
            args.layout.read_bytes(), json.loads(args.bindings.read_bytes()),
        ))
        output = {'artifact_id': artifact_id, 'product_id': args.product_id}
    elif args.command == 'publish':
        source = json.loads(args.source.read_bytes())
        layout = args.layout.read_bytes()
        result = json.loads(args.result.read_bytes())
        result = result.get('result', result)
        snapshot = layout_snapshot(layout)
        if args.handoff_product_id is not None:
            source = numeric_source_from_handoff(source, args.handoff_product_id, layout, result.get('version_id'),
                                                 snapshot=snapshot)
        artifact_id = asyncio.run(repository.save(source, layout, result, snapshot=snapshot))
        output = {'artifact_id': artifact_id, 'product_id': source['product_id']}
    else:
        output = asyncio.run(repository.read(args.product_id, args.artifact_id, include_layout=args.include_layout))
        if output is not None and args.segment:
            output = numeric_page(output, args.segment, conditions=args.conditions, offset=args.offset, limit=args.limit)
    print(json.dumps(output, ensure_ascii=True, allow_nan=False))
    return int(output is None)


if __name__ == '__main__':
    raise SystemExit(main())
