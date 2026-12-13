"""Submit official dividend history to the main Worker or read stored results."""

import argparse
import asyncio
import json
import os
import sys

from ..company_upstream import CompanyUpstream
from ..queue import BullMQTaskQueue
from ..storage import MinioStorage
from ..tasks import MySQLTaskService, UPSTREAM_TASK
from .history import read_dividend_original
from .history_store import MySQLDividendHistory


def _required(env, key):
    value = env.get(key, '').strip()
    if not value:
        raise ValueError(f'缺少 {key}')
    return value


def _storage(env):
    return MinioStorage(_required(env, 'MINIO_ENDPOINT'), int(env.get('MINIO_PORT', '9000')),
                        env.get('MINIO_USE_SSL', 'false') == 'true', _required(env, 'MINIO_ACCESS_KEY'),
                        _required(env, 'MINIO_SECRET_KEY'), _required(env, 'MINIO_BUCKET'))


async def _run(args, env):
    if args.command in {'enqueue', 'job'}:
        crawl_url = _required(env, 'CRAWL_DATABASE_URL')
        product_url = _required(env, 'DATABASE_URL')
        queue = BullMQTaskQueue(_required(env, 'REDIS_URL'), env.get('CRAWL_QUEUE_NAME', '').strip() or 'crawl')
        try:
            tasks = MySQLTaskService(crawl_url, queue=queue, product_database_url=product_url)
            if args.command == 'enqueue':
                selections = [(code, int(year)) for code, year in args.selection] if args.selection else None
                task = await CompanyUpstream(product_url, tasks, None).submit_dividend(
                    args.company_id, names=args.name, selections=selections, request_id=args.request_id or 'initial',
                )
                return {'taskId': task['id'], 'jobId': f"crawl-{task['id']}", 'state': task['status']}
            task = await asyncio.to_thread(tasks.get, int(args.job_id.removeprefix('crawl-')))
            if task['type'] != UPSTREAM_TASK or not any(
                item.get('dividend_request') is not None for item in task['scope']['upstreamSources'].values()
            ):
                raise ValueError('dividend_job_not_found')
            return task
        finally:
            await queue.close()
    store = MySQLDividendHistory(_required(env, 'DATABASE_URL'))
    if args.command == 'original':
        snapshots = store.read(args.company_id, snapshot_id=args.snapshot_id)
        if not snapshots:
            raise ValueError('dividend_snapshot_not_found')
        sys.stdout.buffer.write(await read_dividend_original(_storage(env), snapshots[0]['source']))
        return
    return store.read(args.company_id, name='' if args.catalog else args.name,
                      product_id=args.product_id, history=args.history)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    enqueue = commands.add_parser('enqueue')
    enqueue.add_argument('company_id', type=int)
    enqueue.add_argument('--request-id', help='New ID to request a fresh observation on the main Worker.')
    selection = enqueue.add_mutually_exclusive_group()
    selection.add_argument('--name', action='append', help='Exact AIA option. Repeat to select multiple options.')
    selection.add_argument('--selection', nargs=2, metavar=('PRODUCT_CODE', 'YEAR'), action='append',
                           help='China Life code and report year. Repeat for multiple pairs.')
    job = commands.add_parser('job')
    job.add_argument('job_id')
    read = commands.add_parser('read')
    read.add_argument('company_id', type=int)
    query = read.add_mutually_exclusive_group()
    query.add_argument('--name')
    query.add_argument('--catalog', action='store_true')
    query.add_argument('--product-id', type=int)
    read.add_argument('--history', action='store_true')
    original = commands.add_parser('original')
    original.add_argument('company_id', type=int)
    original.add_argument('snapshot_id', type=int)
    result = asyncio.run(_run(parser.parse_args(), os.environ))
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
