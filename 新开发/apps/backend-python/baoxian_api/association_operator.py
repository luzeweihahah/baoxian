"""Refresh one indexed association detail with an answer entered by its operator."""

import argparse
import asyncio
import io
import os
import sys
from urllib.parse import urlsplit

import httpx
import redis.asyncio as redis

from .association import AssociationGateway, AssociationGatewayError, RateLimitedAssociationGateway
from .association_detail import collect_association_detail
from .index_worker import IndexTaskProcessor
from .ingestion import ProductIngestionService
from .rate_limit import RedisDomainRateLimiter
from .settings import MySQLSettingsService


async def prompt_answer(challenge):
    import tkinter as tk
    from PIL import Image, ImageTk

    root = tk.Tk()
    try:
        root.title('中国保险行业协会 · 验证您的身份')
        root.resizable(False, False)
        with Image.open(io.BytesIO(challenge.image)) as source:
            image = ImageTk.PhotoImage(source, master=root)
        instruction = '请从图中任选两个字输入。' if challenge.kind == 'font' else '请按图填写验证码。'
        tk.Label(root, text=instruction).pack(padx=20, pady=(15, 5))
        tk.Label(root, image=image).pack(padx=20, pady=5)
        entry = tk.Entry(root, show='*', exportselection=False)
        entry.pack(padx=20, pady=5)
        entry.focus_set()
        answer = None
        done = False

        def cancel(_event=None):
            nonlocal done
            done = True

        def submit(_event=None):
            nonlocal answer
            value = entry.get().strip()
            if value:
                answer = value
                cancel()

        root.bind('<Return>', submit)
        root.bind('<Escape>', cancel)
        root.protocol('WM_DELETE_WINDOW', cancel)
        tk.Button(root, text='提交一次', command=submit).pack(padx=20, pady=(5, 15))
        while not done:
            root.update()
            await asyncio.sleep(.05)
        return answer
    finally:
        root.destroy()


def _result(snapshot, out):
    detail = snapshot['detail']['status']
    filing = snapshot['filing']['status']
    unknown = [kind for kind, value in snapshot['disclosures'].items() if value['status'] == 'unknown']
    if detail == 'manual_required':
        status, code = 'manual_required', 3
    elif detail in ('failed', 'invalid'):
        status, code = 'failed', 1
    elif detail == 'complete' and filing == 'verified' and not unknown:
        status, code = 'verified', 0
    else:
        status, code = 'partial', 2
    reason = snapshot['detail']['reason'] or snapshot['filing']['homepage'].get('reason')
    fields = [status, f'detail={detail}', f'filing={filing}']
    if reason:
        fields.append(f'reason={reason}')
    if status == 'partial' and unknown:
        fields.append('unknown=' + ','.join(unknown))
    print(' '.join(fields), file=out)
    return code


async def run(termsno, env, *, prompt=prompt_answer, out):
    if not termsno.strip():
        print('failed reason=empty_termsno', file=out)
        return 1
    termsno = termsno.strip()
    source = env.get('ASSOCIATION_SOURCE', '').strip() or 'real'
    if source != 'real':
        print('failed reason=real_source_required', file=out)
        return 1
    names = ('DATABASE_URL', 'CRAWL_DATABASE_URL', 'REDIS_URL')
    missing = [name for name in names if not env.get(name, '').strip()]
    if missing:
        print('failed reason=missing_config ' + ','.join(missing), file=out)
        return 1
    product_url, crawl_url, redis_url = (env[name].strip() for name in names)
    stage = 'setup'
    try:
        async with httpx.AsyncClient() as client, redis.from_url(redis_url) as redis_client:
            ingestion = ProductIngestionService(product_url)
            if not await asyncio.to_thread(ingestion.has_association_record, termsno):
                print('failed reason=termsno_not_indexed', file=out)
                return 1
            settings = MySQLSettingsService(crawl_url)
            config = await asyncio.to_thread(settings.get)
            if not config['associationCrawlEnabled']:
                print('failed reason=association_disabled', file=out)
                return 1
            gateway = AssociationGateway(client)
            gateway = RateLimitedAssociationGateway(
                gateway, RedisDomainRateLimiter(redis_client), urlsplit(gateway.base_url).hostname,
                lambda: config['domainIntervalMs'],
            )
            stage = 'challenge'
            challenge = await asyncio.wait_for(gateway.request_challenge(), config['requestTimeoutMs'] / 1000)
            stage = 'prompt'
            answer = await prompt(challenge)
            if not answer:
                print('manual_required reason=operator_cancelled', file=out)
                return 3

            # Use the same attempt that refresh_detail writes, without another source request or DB read.
            snapshot = None

            async def read_detail(record, *, verification, request_timeout):
                nonlocal snapshot
                snapshot = await collect_association_detail(
                    gateway, record, verification=verification, request_timeout=request_timeout,
                )
                return snapshot

            stage = 'refresh'
            processor = IndexTaskProcessor(crawl_url, None, ingestion, None, settings, detail_reader=read_detail)
            await processor.refresh_detail(termsno, verification={
                'uuid': challenge.uuid, 'code': answer, 'captchaType': challenge.kind,
            })
            stage = 'close'
        return _result(snapshot, out)
    except AssociationGatewayError as error:
        print(f'failed stage={stage} reason={error.kind}', file=out)
    except TimeoutError:
        print(f'failed stage={stage} reason=timeout', file=out)
    except Exception as error:
        # Exception messages from dependencies can include request or connection details.
        print(f'failed stage={stage} reason={type(error).__name__}', file=out)
    return 1


def main():
    parser = argparse.ArgumentParser(description='为一条已索引的协会记录人工验证并刷新详情证据。')
    parser.add_argument('termsno', help='已索引的协会来源记录编号')
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.termsno, os.environ, out=sys.stdout))
    except KeyboardInterrupt:
        print('failed reason=interrupted')
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
