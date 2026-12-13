"""Idempotent CLI to import versioned insurance scripts from a JSON seed file."""

import argparse
import json
import os
from pathlib import Path
import sys

from .insurance_scripts import MySQLScriptService


DEFAULT_SEED_PATH = Path(__file__).resolve().parents[3] / "config" / "hermes-insurance" / "scripts-seed.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import versioned insurance communication scripts.")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"), help="MySQL product database URL")
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED_PATH, help="Path to scripts-seed.json")
    parser.add_argument("--publish", action="store_true", help="Validate and publish newly inserted drafts")
    parser.add_argument("--actor", default="seed-cli", help="Actor recorded on published versions")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or DATABASE_URL is required")
    service = MySQLScriptService(args.database_url)
    summary = service.import_seed_file(args.seed, publish=args.publish, actor=args.actor)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
