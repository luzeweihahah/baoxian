"""Manually enqueue, consume, or read official dividend history on a dedicated queue."""

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
import sys
from urllib.parse import urlsplit

import httpx
import redis.asyncio as redis

from ..company_gateway import CompanyHttpGateway
from ..company_registry import CompanyRegistry, domain_matches, official_host
from ..queue import BullMQTaskQueue
from ..rate_limit import RedisCompanyLock, RedisDomainRateLimiter
from ..settings import DEFAULTS
from ..storage import MinioStorage
from ..worker import DIVIDEND_JOB, create_dividend_worker
from ..worker_runtime import register_shutdown_signals
from .aia import COMPANY, fetch_public_aia
from .chinalife import ChinaLifeDividendHistoryProcessor
from .history import AiaDividendHistoryProcessor, AiaDividendIdentity, read_dividend_original
from .history_store import MySQLDividendHistory


def _required(env, key):
    value = env.get(key, '').strip()
    if not value:
        raise ValueError(f'缺少 {key}')
    return value


def _queue_config(env):
    name = _required(env, 'DIVIDEND_QUEUE_NAME')
    if name in {'crawl', env.get('CRAWL_QUEUE_NAME', '').strip()}:
        raise ValueError('红利队列需要独立名称')
    return name, _required(env, 'REDIS_URL')


def _storage(env):
    return MinioStorage(_required(env, 'MINIO_ENDPOINT'), int(env.get('MINIO_PORT', '9000')),
                        env.get('MINIO_USE_SSL', 'false') == 'true', _required(env, 'MINIO_ACCESS_KEY'),
                        _required(env, 'MINIO_SECRET_KEY'), _required(env, 'MINIO_BUCKET'))


async def enqueue_dividend_history(queue, company_id, product_names=None, *, selections=None):
    if product_names is not None and selections is not None:
        raise ValueError('select product names or code/year pairs')
    payload = {'companyId': company_id, 'productNames': product_names}
    if selections is not None:
        payload['productSelections'] = [{'productCode': code, 'reportYear': year} for code, year in selections]
    return await queue.queue.add(DIVIDEND_JOB, payload,
                                 {'removeOnComplete': 100, 'removeOnFail': 100})


@asynccontextmanager
async def dividend_worker(env, *, storage=None, client=None, fetch=fetch_public_aia):
    queue_name, redis_url = _queue_config(env)
    database_url = _required(env, 'DATABASE_URL')
    store = MySQLDividendHistory(database_url)
    storage = storage if storage is not None else _storage(env)
    async with redis.from_url(redis_url) as redis_client, httpx.AsyncClient() as default_client:
        limiter = RedisDomainRateLimiter(redis_client)
        gateway = CompanyHttpGateway(client if client is not None else default_client, lambda: DEFAULTS, limiter.wait)
        identity = AiaDividendIdentity(CompanyRegistry(gateway), store)

        async def read_identity(company_id):
            companies = await asyncio.to_thread(store.list)
            company = next((item for item in companies if item['id'] == company_id), None)
            if company is None or company['name'] != COMPANY or not domain_matches(official_host(company) or '', 'aia.com.cn'):
                raise ValueError('dividend_company_not_aia')
            return await identity(company)

        async def limited_fetch(url, payload):
            await limiter.wait(urlsplit(url).netloc, DEFAULTS['domainIntervalMs'])
            return await fetch(url, payload)

        async def wait_for_domain(host):
            await limiter.wait(host, DEFAULTS['domainIntervalMs'])

        # Verify the legal entity before making even the catalog request.
        processor = AiaDividendHistoryProcessor(store.publish, storage, read_identity,
                                                fetch=limited_fetch, read_terms=identity.read_terms)
        china_life = ChinaLifeDividendHistoryProcessor(store, storage, gateway.client, wait_for_domain=wait_for_domain)
        worker = create_dividend_worker(queue_name, redis_url, processor, RedisCompanyLock(redis_client),
                                        china_life=china_life)
        try:
            yield worker
        finally:
            await worker.close()


async def _run(args, env):
    if args.command == 'work':
        stopped = asyncio.Event()
        register_shutdown_signals(asyncio.get_running_loop(), stopped)
        async with dividend_worker(env):
            await stopped.wait()
        return
    if args.command in {'enqueue', 'job'}:
        name, redis_url = _queue_config(env)
        queue = BullMQTaskQueue(redis_url, name)
        try:
            if args.command == 'enqueue':
                selections = [(code, int(year)) for code, year in args.selection] if args.selection else None
                job = await enqueue_dividend_history(queue, args.company_id, args.name, selections=selections)
                return {'jobId': job.id}
            job = await queue.queue.getJob(args.job_id)
            if job is None:
                raise ValueError('dividend_job_not_found')
            return {'jobId': job.id, 'state': await job.getState(), 'result': job.returnvalue,
                    'failedReason': job.failedReason}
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
    commands.add_parser('work')
    enqueue = commands.add_parser('enqueue')
    enqueue.add_argument('company_id', type=int)
    selection = enqueue.add_mutually_exclusive_group()
    selection.add_argument('--name', action='append', help='Exact AIA option. Repeat to select multiple options.')
    selection.add_argument('--selection', nargs=2, metavar=('PRODUCT_CODE', 'YEAR'), action='append',
                           help='China Life code and report year. Repeat for multiple pairs.')
    commands.add_parser('job').add_argument('job_id')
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
