#!/usr/bin/env python3
"""Restore missing enriched articles from a reviewed Git snapshot, without model calls."""

import argparse
from collections import Counter
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from data_transaction import recover_batch, staged_cwd
import enrich_news as news
from news_export import read_json, write_json
from scripts import run_local_grok_update as runner


def missing_articles(current, historical):
    ids = {n['id'] for n in current}
    urls = {news.canonical_url(n.get('url')) for n in current}
    result = []
    for item in historical:
        url = news.canonical_url(item.get('url'))
        if not item.get('id') or not url or not item.get('body'):
            continue
        if item['id'] in ids or url in urls:
            continue
        result.append(item)
        ids.add(item['id'])
        urls.add(url)
    return result


def _read_historical_ref(ref):
    """Read articles from a Git commit (supports both sharded data/articles and legacy news_data_latest.js)."""
    ls = subprocess.check_output(['git', 'ls-tree', '--name-only', ref, '--', 'data/articles'], text=True).strip()
    if ls:
        blob = subprocess.check_output(['git', 'archive', ref, '--', 'data/articles'])
        items = []
        with tarfile.open(fileobj=io.BytesIO(blob), mode='r:') as tar:
            for member in tar.getmembers():
                if member.isfile() and member.name.endswith('.json'):
                    shard = json.loads(tar.extractfile(member).read().decode('utf-8'))
                    if isinstance(shard, dict):
                        items.extend(shard.values())
        return items
    raw = subprocess.check_output(['git', 'show', ref + ':news_data_latest.js'], text=True)
    return json.loads(news._extract_array(raw, 'newsData'))


def restore_archive(ref, apply=False):
    """Caller must hold the updater lock while writing or publishing."""
    recover_batch(ROOT)
    ref = subprocess.check_output(['git', 'rev-parse', '--verify', ref + '^{commit}'], text=True).strip()
    historical = _read_historical_ref(ref)
    current = news.read_existing()
    restored = missing_articles(current, historical)
    merged = news.merge_articles(current + restored)
    assert {n['id'] for n in current}.issubset({n['id'] for n in merged})
    report = {
        'ref': ref,
        'before': len(current),
        'restored': len(restored),
        'after': len(merged),
        'categories': dict(Counter(n.get('category') for n in restored)),
        'applied': apply,
    }
    if apply and restored:
        feed = read_json('data/feed.json', None)
        if not isinstance(feed, dict):
            raise SystemExit('Current feed missing; refusing to replace the digest.')
        with staged_cwd(ROOT):
            news._write_data(merged, feed.get('digest', {}))
            status = read_json('data/status.json', {})
            status['total'] = len(merged)
            write_json('data/status.json', status)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', required=True, help='Reviewed historical commit')
    parser.add_argument('--apply', action='store_true', help='Write exports under the updater lock')
    args = parser.parse_args()
    os.chdir(ROOT)
    with runner.LOCK_FILE.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Updater is running; retry when it releases the lock.')
        print(json.dumps(restore_archive(args.ref, args.apply), ensure_ascii=False))


if __name__ == '__main__':
    main()
