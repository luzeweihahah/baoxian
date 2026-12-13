"""Operator CLI for external Codex. Never mounted as a business or Hermes tool."""
import argparse
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from .codex_checks import digest, encode, require
from .codex_release import audit, collect, export_sources, fingerprint, freeze, publish, _load, _save
from .codex_session import session_options
from .documents import DocumentService, _layout_key, _check_saved_layout
from .storage import MinioStorage


def services(env):
    url, crawl = env['DATABASE_URL'], env['CRAWL_DATABASE_URL']
    storage = MinioStorage(env.get('MINIO_ENDPOINT','127.0.0.1'), int(env.get('MINIO_PORT','9000')),
                           env.get('MINIO_USE_SSL','false') == 'true', env['MINIO_ACCESS_KEY'],
                           env['MINIO_SECRET_KEY'], env.get('MINIO_BUCKET','baoxian-documents'))
    return DocumentService(url, crawl, storage), url, crawl


async def acquire(args, docs, url, crawl):
    import httpx
    import redis.asyncio as redis
    from . import worker_runtime as worker
    from .agent_runtime.upstream import ProductScope, ProductServices, run_upstream
    from .companies import MySQLCompanyService
    from .products import MySQLProductService

    settings = worker.MySQLSettingsService(crawl)
    async with httpx.AsyncClient() as client, redis.from_url(os.environ['REDIS_URL']) as cache:
        limiter = worker.RedisDomainRateLimiter(cache)
        registry = worker.CompanyRegistry(worker.CompanyHttpGateway(client, settings.get, limiter.wait))

        async def download(url, **kwargs):
            return await worker.download_official_material(url, client=client, **kwargs)

        ingestion = worker.DocumentIngestionService(url, crawl, docs.storage, download)
        processor = worker.CompanyDocumentProcessor(crawl, registry, ingestion,
                                                     worker.MySQLReviewReporter(crawl), limiter)
        scoped = ProductServices(MySQLProductService(url, crawl),
                                 worker.build_association(os.environ, client, limiter, settings),
                                 registry, processor, docs)
        return await run_upstream(args.goal, scope=ProductScope({'id':args.company_id}, (args.product_id,),
                                                                tuple(args.category)),
                                  task_id=uuid4().hex, session_config=session_options(args.plan),
                                  output_dir=args.output, company_service=MySQLCompanyService(url),
                                  product_services=scoped)


def merge_revision(body, revision):
    from .numeric_pdf.common import stable_hash
    from .numeric_pdf.chunking import build_chunks
    layout = json.loads(body)
    require(revision['input_sha256'] == digest(body) and not revision.get('revision_issues')
            and layout['document_type'] == 'brochure'
            and all(layout[k] == revision[k] for k in ('source_sha256','page_count')), 'stale_revision')
    before = {t['table_id']: t['page'] for t in layout['tables']}
    after = {t['table_id']: t['page'] for t in revision['tables']}
    require(len(after) == len(revision['tables']) and before.items() <= after.items(), 'lost_table_reference')
    layout['tables'] = revision['tables']
    for p in layout['pages']:
        p['table_count'] = sum(n == p['page_number'] for n in after.values())
    for k in ('layout_sha256','chunks','tokenizer','chunk_budget'):
        layout.pop(k, None)
    layout['layout_sha256'] = stable_hash(layout)
    chunks = build_chunks(layout, layout['layout_sha256'])
    layout.update(chunks=chunks['chunks'], tokenizer=chunks['tokenizer'], chunk_budget=chunks['budget'])
    return encode(layout)


async def run(args):
    if args.command == 'annotate':
        body = args.layout.read_bytes()
        layout, decisions = json.loads(body), _load(args.decisions)
        require(layout['document_type'] == 'brochure' and decisions['input_sha256'] == digest(body)
                and not decisions['unresolved'], 'annotation_identity_or_scope')
        by_id = {t['table_id']: t for t in layout['tables']}
        require(len(by_id) == len(layout['tables']) and decisions['reviews'], 'invalid_annotation_scope')
        for tid, review in decisions['reviews'].items():
            require(tid in by_id and review.get('column_header_paths'), 'invalid_table_review')
            by_id[tid]['illustration_review'] = review
        revision = dict(input_sha256=digest(body), source_sha256=layout['source_sha256'],
                        page_count=layout['page_count'],tables=layout['tables'])
        return dict(revision_sha256=_save(args.output, revision))
    if args.command == 'notice':
        from .dividend.notices import NoticeReader, NOTICES
        require(args.key in NOTICES, 'unknown_notice')
        data, failure = await NoticeReader(args.directory).read(args.key, 'snapshot')
        require(not failure and data['rows'], f'unavailable_notice {failure}')
        return dict(sha256=_save(args.directory/f'{args.key}.json', data))
    if args.command == 'freeze':
        return dict(pin=freeze(args.source, args.blind))
    if args.command == 'numeric':
        from .agent_runtime.runtime import run_numeric_table_task
        result = run_numeric_table_task(task_id=args.task, goal=args.goal, pdf=args.pdf, layout=args.layout,
                                        task_dir=args.output, session_config=session_options(args.plan))
        return {k:result.get(k) for k in ('status','submitted_this_run','error')}
    docs, url, crawl = services(os.environ)
    pid = args.product_id
    require(pid > 0,'invalid_product_id')
    if args.command == 'acquire':
        result = await acquire(args, docs, url, crawl)
        return dict(status=result['external']['status'], manifest=str(args.output/result['manifestPath']))
    if args.command == 'export':
        return dict(inventory_sha256=await export_sources(docs, pid, args.output))
    if args.command == 'parse':
        rows = await docs._current_layout_documents(pid)
        require(rows, 'empty_product')
        args.output.mkdir(parents=True, exist_ok=False)
        for row in rows:
            body = await docs.parse_document(row['id'], force=args.force)
            (args.output/f"{row['id']}.json").write_bytes(body)
        return dict(documents=len(rows))
    if args.command == 'revise':
        row = next(r for r in await docs._current_layout_documents(pid) if r['id'] == args.document_id)
        key = _layout_key(row)
        obj = await docs.storage.get_if_present(key)
        body = merge_revision(obj['body'], _load(args.revision))
        _check_saved_layout(body, row)
        require(await docs.storage.put_if_match(key,body,'application/json',obj['etag']), 'staging_changed')
        return dict(layout_sha256=digest(body))
    staged = await collect(docs, url, pid, args.artifact)
    if args.command == 'inspect':
        return dict(inputs=fingerprint(*staged))
    report = audit(pid, staged, args.blind, args.pin, _load(args.candidate))
    sha = _save(args.report, report)
    if args.command == 'publish':
        return dict(release=await publish(docs, staged, report))
    return dict(report_sha256=sha, checks=report['checks'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    annotate = commands.add_parser('annotate')
    for field in ('layout','decisions','output'):
        annotate.add_argument(field,type=Path)
    notice = commands.add_parser('notice')
    notice.add_argument('key')
    notice.add_argument('directory', type=Path)
    for name in ('acquire','export','parse','numeric','revise','freeze','inspect','check','publish'):
        p = commands.add_parser(name)
        if name not in ('freeze','numeric'):
            p.add_argument('product_id', type=int)
        if name in ('acquire','numeric'):
            p.add_argument('--plan', type=Path, help='JSON calls, defaults to interactive JSON lines')
            p.add_argument('--goal', required=True)
        if name == 'acquire':
            p.add_argument('company_id', type=int)
            p.add_argument('--category', action='append', default=[])
        if name in ('acquire','export','parse','numeric'):
            p.add_argument('output', type=Path)
        if name == 'parse':
            p.add_argument('--force',action='store_true')
        if name == 'numeric':
            p.add_argument('task')
            p.add_argument('pdf', type=Path)
            p.add_argument('layout', type=Path)
        if name == 'revise':
            p.add_argument('document_id', type=int)
            p.add_argument('revision', type=Path)
        if name == 'freeze':
            p.add_argument('source', type=Path)
        if name in ('check','publish','inspect'):
            p.add_argument('--artifact', action='append', type=int, default=[])
        if name in ('freeze','check','publish'):
            p.add_argument('blind', type=Path)
        if name in ('check','publish'):
            p.add_argument('pin')
            p.add_argument('candidate', type=Path)
            p.add_argument('report', type=Path)
    result = asyncio.run(run(parser.parse_args()))
    print(json.dumps(result,ensure_ascii=False))
    return int(result.get('status','completed') != 'completed')


if __name__ == '__main__':
    raise SystemExit(main())
