"""Publish a reviewed company profile manifest or read back retained evidence."""

import argparse
import asyncio
from datetime import date
import json
import os
from pathlib import Path

from .company_profile import CompanyProfile
from .storage import MinioStorage


def _storage():
    return MinioStorage(os.environ['MINIO_ENDPOINT'], int(os.environ.get('MINIO_PORT', '9000')),
                        os.environ.get('MINIO_USE_SSL', 'false').lower() == 'true',
                        os.environ['MINIO_ACCESS_KEY'], os.environ['MINIO_SECRET_KEY'],
                        os.environ['MINIO_BUCKET'])


async def _run(args):
    storage = _storage() if args.command in ('publish', 'original') else None
    profile = CompanyProfile(os.environ['DATABASE_URL'], storage)
    if args.command == 'publish':
        manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
        ids = await profile.publish(args.company_id, manifest['companyName'], manifest['source'],
                                    args.original.read_bytes(), manifest['facts'])
        return {'companyId': args.company_id, 'factIds': ids}
    if args.command == 'original':
        result = await profile.read_original(args.company_id, args.fact_id)
        with args.output.open('xb') as destination:
            destination.write(result['body'])
        return {'path': str(args.output), 'source': result['source']}
    if args.command == 'identify':
        return profile.identify(args.namespace, args.code, as_of=args.as_of)
    return profile.read(args.company_id, as_of=args.as_of, institution_key=args.institution_key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    publish = commands.add_parser('publish')
    publish.add_argument('company_id', type=int)
    publish.add_argument('manifest', type=Path)
    publish.add_argument('original', type=Path)

    read = commands.add_parser('read')
    read.add_argument('company_id', type=int)
    read.add_argument('--as-of', type=date.fromisoformat)
    read.add_argument('--institution-key')

    identify = commands.add_parser('identify')
    identify.add_argument('namespace')
    identify.add_argument('code')
    identify.add_argument('--as-of', type=date.fromisoformat)

    original = commands.add_parser('original')
    original.add_argument('company_id', type=int)
    original.add_argument('fact_id', type=int)
    original.add_argument('output', type=Path)

    result = asyncio.run(_run(parser.parse_args()))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
