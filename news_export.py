"""Versioned JSON exports shared by the updater and the website."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path

DATA_DIR = Path('data')
INDEX_DIR = DATA_DIR / 'index'
BEIJING_TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(filename, value):
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n'
    if path.exists() and path.read_text(encoding='utf-8') == encoded:
        return encoded
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(encoded, encoding='utf-8')
    os.replace(temp, path)
    return encoded


def read_json(filename, default):
    try:
        return json.loads(Path(filename).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def index_row(item):
    row = {
        **{k: item.get(k, '') for k in ('id', 'title', 'category', 'source', 'ts', 'url')},
        'summary': str(item.get('summary', ''))[:180],
        'tags': list(item.get('tags') or [])[:6],
        'stocks': [{k: s.get(k, '') for k in ('name', 'ticker')} for s in (item.get('stocks') or [])[:4]],
    }
    if not row['ts'] and item.get('discovered_at'):
        row['discovered_at'] = str(item.get('discovered_at') or '')
    return row


def beijing_month(item):
    raw = item.get('ts') or item.get('published_at') or item.get('discovered_at') or ''
    if not raw:
        return 'unknown'
    try:
        dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BEIJING_TZ).strftime('%Y-%m')
    except Exception:
        return 'unknown'


def index_version(months_meta):
    payload = '\n'.join(f"{m['month']}:{m['sha256']}" for m in months_meta).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:16]


def export_news(items, front, digest, *, write_legacy_index=None):
    if write_legacy_index is None:
        write_legacy_index = os.environ.get('AID_WRITE_LEGACY_INDEX', '0') == '1'
    shards = {}
    month_buckets = {}
    flat_index = [] if write_legacy_index else None
    for n in items:
        row = index_row(n)
        month = beijing_month(n)
        month_buckets.setdefault(month, []).append(row)
        if flat_index is not None:
            flat_index.append(row)
        shards.setdefault(str(n['id'])[:2], {})[str(n['id'])] = n

    for shard, articles in shards.items():
        write_json(DATA_DIR / 'articles' / (shard + '.json'), articles)

    ordered_months = sorted((m for m in month_buckets if m != 'unknown'), reverse=True)
    if 'unknown' in month_buckets:
        ordered_months.append('unknown')

    months_meta = []
    for month in ordered_months:
        rows = month_buckets[month]
        encoded = write_json(INDEX_DIR / f'{month}.json', rows)
        sha = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
        months_meta.append({
            'month': month,
            'file': f'index/{month}.json',
            'count': len(rows),
            'sha256': sha,
        })

    version = index_version(months_meta)
    write_json(INDEX_DIR / 'manifest.json', {
        'schema': 1,
        'version': version,
        'total': len(items),
        'months': months_meta,
    })
    if flat_index is not None:
        write_json(DATA_DIR / 'index.json', flat_index)

    write_json(DATA_DIR / 'feed.json', {
        'version': version, 'items': front, 'digest': digest, 'total': len(items),
        'categories': dict(Counter(n.get('category', '') for n in items)),
        'sources': dict(Counter(n.get('source', '') for n in items)),
    })
    return version


def write_status(*, added=0, total=None, latest=None, pending=0, exhausted=0, review=0,
                 sources=None, error=None, backfill=None):
    previous = read_json(DATA_DIR / 'status.json', {})
    timestamp = now()
    if sources and not any(source.get('ok') for source in sources):
        error = error or 'all_sources_failed'
    partial = pending or exhausted or review or any(not source.get('ok') for source in (sources or []))
    status = {
        **previous, 'checkedAt': timestamp, 'added': added,
        'pendingRetries': pending, 'exhaustedRetries': exhausted, 'pendingReview': review,
        'state': 'error' if error else ('partial' if partial else 'ok'), 'error': error,
    }
    if total is not None:
        status['total'] = total
    if latest:
        status['latestPublishedAt'] = latest
    if added:
        status['lastIngestedAt'] = timestamp
    if sources is not None:
        status['sources'] = sources
    if backfill is not None:
        status['backfill'] = backfill
    write_json(DATA_DIR / 'status.json', status)
    return status
