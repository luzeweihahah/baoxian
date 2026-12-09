"""Capture the registered official notice snapshots for reproducible HTTP replay."""

import argparse
import asyncio
from hashlib import sha256
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from .notices import NOTICES, fetch_public_notice, parse_notice


async def capture(directory, keys):
    directory.mkdir(parents=True, exist_ok=True)
    receipts = []
    for key in keys:
        notice = NOTICES[key]
        record = {'key': key, 'url': notice.url}
        try:
            body = await fetch_public_notice(notice)
            rows = parse_notice(notice, body)
            target = directory / f'{key}.html'
            record.update(sha256=sha256(body).hexdigest(), bytes=len(body), rows=len(rows),
                          fetched_at=datetime.now(timezone.utc).isoformat())
            stream = NamedTemporaryFile(dir=directory, suffix='.partial', delete=False)
            temp = Path(stream.name)
            try:
                with stream:
                    stream.write(body)
                try:
                    target.hardlink_to(temp)
                except FileExistsError:
                    if target.read_bytes() != body:
                        raise ValueError('snapshot_differs_from_existing_use_new_directory') from None
            finally:
                temp.unlink()
            record.update(status='captured', file=target.name)
        except (ValueError, OSError, httpx.HTTPError) as error:
            record.update(status='unavailable', reason=str(error))
        receipts.append(record)
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('keys', nargs='*', metavar='SOURCE', help=', '.join(NOTICES))
    args = parser.parse_args()
    keys = list(dict.fromkeys(args.keys)) or list(NOTICES)
    if unknown := set(keys) - NOTICES.keys():
        parser.error(f'unknown sources: {", ".join(sorted(unknown))}')
    result = asyncio.run(capture(args.directory, keys))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(any(record['status'] != 'captured' for record in result))


if __name__ == '__main__':
    raise SystemExit(main())
