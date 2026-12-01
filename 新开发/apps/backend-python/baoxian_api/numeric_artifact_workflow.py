"""Publish and read validated numeric table artifacts."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from .agent_runtime.artifacts import TaskArtifacts
from .agent_runtime.numeric_tables import normalize_numeric_tables
from .documents import DocumentService
from .numeric_artifacts import NumericTableArtifactRepository
from .numeric_contract import digest, numeric_source_from_handoff
from .storage import MinioStorage


async def normalize_handoff(repository, handoff, product_id, pdf, layout_body, bindings, task_dir):
    """Normalize the exact upstream layout, then publish it through the same checks."""
    if digest(pdf) != handoff.get('sha256'):
        raise ValueError('numeric_handoff_pdf_hash_mismatch')
    source = numeric_source_from_handoff(handoff, product_id, layout_body, None)
    task = TaskArtifacts(pdf, json.loads(layout_body), task_dir)
    result = normalize_numeric_tables(task, version_id=task.base_version_id,
                                      segments=bindings['segments'], unresolved=bindings.get('unresolved', ()))
    source['layout_revision_id'] = task.base_version_id
    return await repository.save(source, layout_body, result)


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
    for field in ('handoff', 'pdf', 'layout', 'bindings', 'task_dir'):
        normalize.add_argument(field, type=Path)
    read = commands.add_parser('read')
    read.add_argument('product_id', type=int)
    read.add_argument('artifact_id', type=int)
    args = parser.parse_args(argv)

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
            repository, json.loads(args.handoff.read_bytes()), args.product_id, args.pdf.read_bytes(),
            args.layout.read_bytes(), json.loads(args.bindings.read_bytes()), args.task_dir,
        ))
        output = {'artifact_id': artifact_id, 'product_id': args.product_id}
    elif args.command == 'publish':
        source = json.loads(args.source.read_bytes())
        layout = args.layout.read_bytes()
        result = json.loads(args.result.read_bytes())
        result = result.get('result', result)
        if args.handoff_product_id is not None:
            source = numeric_source_from_handoff(source, args.handoff_product_id, layout, result.get('version_id'))
        artifact_id = asyncio.run(repository.save(source, layout, result))
        output = {'artifact_id': artifact_id, 'product_id': source['product_id']}
    else:
        output = asyncio.run(repository.read(args.product_id, args.artifact_id))
    print(json.dumps(output, ensure_ascii=True, allow_nan=False))
    return int(output is None)


if __name__ == '__main__':
    raise SystemExit(main())
