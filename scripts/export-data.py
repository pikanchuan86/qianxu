#!/usr/bin/env python3
"""Rebuild derived exports (feed, monthly indices, manifest) from authoritative data/articles shards."""
import fcntl
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from data_transaction import read_archive, recover_batch, validate_exports
import enrich_news as news
from scripts import run_local_grok_update as runner


def main():
    os.chdir(ROOT)
    with runner.LOCK_FILE.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover_batch(ROOT)
        items, digest = read_archive(ROOT)
        news.write_data(items, digest, repair_exports=True)
        summary = validate_exports(ROOT, require_manifest=True)
        print(json.dumps({'articles': summary['total'], 'frontend': summary['frontend'], 'version': summary['version']}))


if __name__ == '__main__':
    main()
