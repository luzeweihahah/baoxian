"""Queue an explicitly selected legacy capture for company evidence migration."""

import argparse
import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from .company_materials import RetainedSolvencyReports
from .company_upstream import CompanyUpstream, SourceObservation
from .queue import BullMQTaskQueue
from .storage import MinioStorage
from .tasks import MySQLTaskService


def _checked_body(root, path, digest):
    candidate = (root / path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError('original is outside the capture directory')
    body = candidate.read_bytes()
    if sha256(body).hexdigest() != digest:
        raise ValueError('retained original SHA-256 mismatch')
    return body


def manifest_observations(path, company_id):
    path = path.resolve()
    data = json.loads(path.read_bytes())
    if data['company_id'] != company_id:
        raise ValueError('manifest company_id does not match the selected legal entity')
    for row in data['observations']:
        item = dict(row)
        source = item.pop('original', None)
        if source is not None:
            item['provenance'] = {**item.get('provenance', {}), 'retained_manifest': path.name,
                                  'retained_path': source['path'], 'retained_sha256': source['sha256']}
            try:
                item['body'] = _checked_body(path.parent, source['path'], source['sha256'])
            except (OSError, ValueError) as error:
                item.pop('facts', None)
                item.pop('coverage', None)
                item['failure'] = str(error) if isinstance(error, ValueError) else 'retained_original_unavailable'
        yield SourceObservation.model_validate(item)


def solvency_observations(root, company_id):
    retained = RetainedSolvencyReports([root])
    records, _ = retained.scan(company_id)
    for root, receipt in records:
        candidate = receipt['candidate']
        original = receipt['original']
        url = original['url'] if original else candidate['url']
        item = dict(category='solvency', source='official_solvency_reports', source_url=url,
                    source_scope=urlsplit(url).hostname, record_key='solvency_summary',
                    report_period=candidate['reportPeriod'], unit='report_version',
                    fetched_at=receipt['capturedAt'], content_type='application/pdf',
                    ownership={'basis': 'disclosing_legal_entity'},
                    provenance={'retained_receipt': receipt['resultPath'],
                                'source_kind': candidate['version'], 'disclosed_on': candidate['disclosedOn']})
        if original:
            try:
                item['body'] = _checked_body(root, original['path'], original['sha256'])
            except (OSError, ValueError):
                item['failure'] = 'retained_original_unavailable_or_invalid'
            else:
                item['facts'] = {'solvency_receipt': {
                    key: receipt[key] for key in ('companyId', 'candidate', 'status', 'issues', 'facts')
                }}
                item['facts']['solvency_receipt']['original'] = {
                    key: value for key, value in original.items() if key != 'path'
                }
        else:
            item['failure'] = 'retained_solvency_acquisition_failed'
        yield SourceObservation.model_validate(item)


async def _run(args, env):
    load = manifest_observations if args.command == 'import-manifest' else solvency_observations
    observations = list(load(args.capture, args.company_id))
    queue = BullMQTaskQueue(env['REDIS_URL'], env.get('CRAWL_QUEUE_NAME', '').strip() or 'crawl')
    try:
        product_url, crawl_url = env['DATABASE_URL'], env['CRAWL_DATABASE_URL']
        tasks = MySQLTaskService(crawl_url, queue=queue, product_database_url=product_url)
        storage = MinioStorage(env['MINIO_ENDPOINT'], int(env.get('MINIO_PORT', '9000')),
                               env.get('MINIO_USE_SSL', 'false').lower() == 'true',
                               env['MINIO_ACCESS_KEY'], env['MINIO_SECRET_KEY'], env['MINIO_BUCKET'])
        task = await CompanyUpstream(product_url, tasks, storage).submit(args.company_id, observations)
        return {'taskId': task['id'], 'status': task['status'], 'sourceCount': len(task['units'])}
    finally:
        await queue.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('import-manifest', 'import-solvency'):
        command = commands.add_parser(name)
        command.add_argument('company_id', type=int)
        command.add_argument('capture', type=Path)
    print(json.dumps(asyncio.run(_run(parser.parse_args(), os.environ)), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
