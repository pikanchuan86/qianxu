"""Validate and install complete sharded news batches under the updater's file lock.

The website reads committed Git snapshots under data/. Authoritative archive articles
live in data/articles/00.json..ff.json and search indices are sharded by Beijing month
under data/index/YYYY-MM.json + data/index/manifest.json. Local replacements are
journaled so a killed writer is rolled back before another batch can be published.

Staging uses hardlinks (every writer uses atomic temp+replace) and fast manifest
verification to keep transaction overhead under ~0.5s even at 30k+ articles.
"""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from news_export import beijing_month, index_row, index_version

DATA_FILES = (
    'seen_urls.json',
    'retry_queue.json',
    'backfill_queue.json',
    'data',
)
MANIFEST = 'data/batch.json'
WORK = '.data-transaction'


class BatchValidationError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise BatchValidationError(message)


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise BatchValidationError(f'invalid JSON: {Path(path).name}') from exc


def _ts_sort_key(item):
    raw = item.get('ts') or item.get('published_at') or item.get('discovered_at') or ''
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def read_archive_shards(root):
    """Read authoritative archive from data/articles/*.json, failing closed on corruption."""
    root = Path(root)
    articles_dir = root / 'data' / 'articles'
    _require(articles_dir.is_dir(), 'data/articles directory is missing')
    by_id = {}
    for path in sorted(articles_dir.glob('*.json')):
        _require(not path.is_symlink(), f'symlink in articles: {path.name}')
        _require(re.fullmatch(r'[0-9a-f]{2}', path.stem) is not None, f'invalid shard name: {path.name}')
        shard = _json(path)
        _require(isinstance(shard, dict), f'invalid article shard: {path.name}')
        for key, value in shard.items():
            _require(isinstance(key, str) and re.fullmatch(r'[0-9a-f]{16}', key) is not None,
                     f'invalid article ID: {key}')
            _require(key[:2] == path.stem, f'invalid shard placement: {key} in {path.name}')
            _require(key not in by_id, f'duplicate article ID: {key}')
            _require(isinstance(value, dict) and value.get('id') == key, f'invalid article payload: {key}')
            by_id[key] = value
    items = sorted(by_id.values(), key=_ts_sort_key, reverse=True)
    return items, by_id


def read_archive(root):
    """Return (items, digest) from sharded archive + feed.json."""
    root = Path(root)
    items, _ = read_archive_shards(root)
    feed_path = root / 'data' / 'feed.json'
    digest = {}
    if feed_path.exists():
        feed = _json(feed_path)
        _require(isinstance(feed, dict) and isinstance(feed.get('digest'), dict), 'invalid feed digest')
        digest = feed['digest']
    return items, digest


def _inventory(root):
    result = {}
    for name in DATA_FILES:
        path = root / name
        _require(not path.is_symlink(), f'symlink in data: {name}')
        if not path.exists():
            continue
        paths = path.rglob('*') if path.is_dir() else [path]
        for file in paths:
            _require(not file.is_symlink(), f'symlink in data: {file.name}')
            if file.is_file():
                result[file.relative_to(root).as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
    return result


def verify_manifest(root, *, minimum=0):
    """Fast SHA-256 checksum verification against data/batch.json (~60ms vs 500ms full JSON parse)."""
    root = Path(root)
    manifest_path = root / MANIFEST
    _require(manifest_path.exists(), 'batch manifest missing')
    manifest = _json(manifest_path)
    current = _inventory(root)
    current.pop(MANIFEST, None)
    _require(manifest.get('schema') == 1 and manifest.get('files') == current, 'batch checksum mismatch')
    feed = _json(root / 'data' / 'feed.json')
    front = feed.get('items')
    _require(isinstance(front, list) and len(front) >= minimum, f'frontend has fewer than {minimum} items')
    _require(manifest.get('total') == feed.get('total') and manifest.get('version') == feed.get('version'),
             'batch metadata mismatch')
    return {'total': manifest['total'], 'frontend': len(front), 'version': manifest['version'], 'files': current}


def _read_indexed_ids(root):
    """Read all archived IDs from already-verified monthly index shards (faster than full bodies)."""
    root = Path(root)
    idx_manifest = _json(root / 'data' / 'index' / 'manifest.json')
    ids = []
    for entry in idx_manifest.get('months') or []:
        rows = _json(root / 'data' / entry['file'])
        for row in rows:
            ids.append(row['id'])
    return ids


def validate_exports(root, *, previous_ids=(), require_manifest=False, minimum=0):
    root = Path(root)
    try:
        items, by_id = read_archive_shards(root)
        ids = list(by_id.keys())
        _require(set(previous_ids).issubset(by_id), 'batch would remove archived articles')

        index_manifest_path = root / 'data' / 'index' / 'manifest.json'
        _require(index_manifest_path.exists(), 'data/index/manifest.json is missing')
        idx_manifest = _json(index_manifest_path)
        _require(isinstance(idx_manifest, dict) and idx_manifest.get('schema') == 1, 'invalid index manifest schema')
        _require(idx_manifest.get('total') == len(items), 'index manifest total does not match archive')
        months = idx_manifest.get('months')
        _require(isinstance(months, list), 'index manifest months must be a list')

        expected_by_month = {}
        for item in items:
            expected_by_month.setdefault(beijing_month(item), {})[item['id']] = index_row(item)

        seen_months = set()
        indexed_ids = set()
        for entry in months:
            _require(isinstance(entry, dict), 'invalid index month entry')
            month = entry.get('month')
            rel_file = entry.get('file')
            _require(isinstance(month, str) and month not in seen_months, f'duplicate or invalid month: {month}')
            _require(rel_file == f'index/{month}.json', f'invalid month file path: {rel_file}')
            seen_months.add(month)
            month_path = root / 'data' / rel_file
            _require(month_path.is_file() and not month_path.is_symlink(), f'missing index shard: {rel_file}')
            raw_bytes = month_path.read_bytes()
            _require(hashlib.sha256(raw_bytes).hexdigest() == entry.get('sha256'),
                     f'index shard checksum mismatch: {month}')
            rows = json.loads(raw_bytes.decode('utf-8'))
            _require(isinstance(rows, list) and len(rows) == entry.get('count'),
                     f'index shard count mismatch: {month}')
            expected_rows = expected_by_month.get(month)
            _require(expected_rows is not None and len(rows) == len(expected_rows),
                     f'index shard contents differ from archive: {month}')
            for row in rows:
                row_id = row.get('id')
                _require(row_id in expected_rows and row_id not in indexed_ids,
                         f'unexpected index row: {row_id}')
                _require(row == expected_rows[row_id], f'index row differs from archive: {row_id}')
                indexed_ids.add(row_id)

        _require(seen_months == set(expected_by_month.keys()), 'index months do not match archive')
        _require(indexed_ids == set(by_id.keys()), 'index IDs do not match archive')
        expected_version = index_version(months)
        _require(idx_manifest.get('version') == expected_version, 'index manifest version mismatch')

        legacy_index_path = root / 'data' / 'index.json'
        if legacy_index_path.exists():
            legacy_index = _json(legacy_index_path)
            _require(isinstance(legacy_index, list) and len(legacy_index) == len(items),
                     'legacy index.json length differs from archive')

        feed = _json(root / 'data' / 'feed.json')
        _require(isinstance(feed, dict), 'invalid feed.json')
        front = feed.get('items')
        digest = feed.get('digest')
        _require(isinstance(front, list) and isinstance(digest, dict), 'invalid feed items or digest')
        _require(len(front) >= minimum, f'frontend has fewer than {minimum} items')
        _require(feed.get('total') == len(items), 'feed total does not match archive')
        _require(feed.get('version') == expected_version, 'feed version does not match index')
        _require(feed.get('categories') == dict(Counter(n.get('category', '') for n in items)),
                 'category counts differ')
        _require(feed.get('sources') == dict(Counter(n.get('source', '') for n in items)),
                 'source counts differ')
        _require(len({n['id'] for n in front}) == len(front), 'duplicate frontend IDs')
        for row in front:
            _require(row['id'] in by_id, 'frontend article absent from archive')
            _require(all(by_id[row['id']].get(k) == v for k, v in row.items()),
                     'frontend fields differ from archive')

        for name, kind in [('seen_urls.json', list), ('retry_queue.json', dict), ('backfill_queue.json', dict)]:
            if (root / name).exists():
                _require(isinstance(_json(root / name), kind), f'invalid {name}')

        status_path = root / 'data' / 'status.json'
        if status_path.exists():
            status = _json(status_path)
            _require(isinstance(status, dict), 'invalid status')
            _require(status.get('total', len(items)) == len(items), 'status total differs from archive')

        manifest_path = root / MANIFEST
        if require_manifest or manifest_path.exists():
            manifest = _json(manifest_path)
            current = _inventory(root)
            current.pop(MANIFEST, None)
            _require(manifest.get('schema') == 1 and manifest.get('files') == current,
                     'batch checksum mismatch')
            _require(manifest.get('total') == len(items) and manifest.get('version') == feed['version'],
                     'batch metadata mismatch')

        return {'total': len(items), 'frontend': len(front), 'version': feed['version'], 'ids': ids}
    except BatchValidationError:
        raise
    except (KeyError, TypeError, AttributeError, OSError, ValueError) as exc:
        raise BatchValidationError(f'incomplete news batch: {exc}') from exc


def _write_bytes(path, data, temp_dir=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=temp_dir or path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _write_json(path, value):
    _write_bytes(path, (json.dumps(value, ensure_ascii=False, sort_keys=True) + '\n').encode('utf-8'))


def _link_or_copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _copy_data(source, target):
    """Hardlink immutable snapshots in milliseconds (all writers use atomic temp+replace)."""
    for name in DATA_FILES:
        path = source / name
        if path.is_dir():
            for file in path.rglob('*'):
                if file.is_file():
                    _link_or_copy(file, target / file.relative_to(source))
        elif path.exists():
            _link_or_copy(path, target / name)


def _recover_locked(root):
    work = root / WORK
    if not work.exists():
        return False
    _require(not work.is_symlink(), 'transaction directory must not be a symlink')
    if not (work / 'journal.json').exists():
        children = list(work.iterdir())
        _require(all(child.is_file() and not child.is_symlink()
                     and child.name.startswith('.journal.json.') for child in children),
                 'transaction journal missing; inspect recovery files')
        for child in children:
            child.unlink()
        work.rmdir()
        return True
    journal = _json(work / 'journal.json')
    _require(journal.get('state') in ('preparing', 'applying', 'complete'), 'unknown transaction state')
    if journal['state'] == 'applying':
        before, after = journal['before'], journal['after']
        for name in journal['changed']:
            _require(name in before or name in after, 'invalid recovery path')
            _require(name in DATA_FILES or (name.startswith('data/') and '..' not in Path(name).parts),
                     'unsafe recovery path')
            target = root / name
            _require(not target.is_symlink(), 'recovery target is a symlink')
            current = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
            _require(current in (before.get(name), after.get(name)), f'concurrent change during recovery: {name}')
        for name in journal['changed']:
            if name in before:
                backup = (work / 'previous' / name).read_bytes()
                _require(hashlib.sha256(backup).hexdigest() == before[name], 'invalid transaction backup')
                _write_bytes(root / name, backup, temp_dir=work)
            elif (root / name).exists():
                (root / name).unlink()
        _write_json(work / 'journal.json', {**journal, 'state': 'complete'})
    for child in work.iterdir():
        if child.name == 'journal.json':
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    (work / 'journal.json').unlink()
    work.rmdir()
    return True


@contextmanager
def _lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.data-transaction.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def recover_batch(root):
    root = Path(root).resolve()
    with _lock(root):
        return _recover_locked(root)


@contextmanager
def transaction_lock(root):
    """Keep recovery, validation and publishing exclusive with data installation."""
    root = Path(root).resolve()
    with _lock(root):
        _recover_locked(root)
        yield root


@contextmanager
def data_batch(root=None, *, repair_exports=False, allow_remove=False):
    """Yield a private staging directory, then validate and install its outputs."""
    root = Path(root or Path.cwd()).resolve()
    with _lock(root):
        _recover_locked(root)
        before = _inventory(root)
        previous_ids = []
        has_archive = (root / 'data' / 'articles').is_dir() and any((root / 'data' / 'articles').glob('*.json'))
        if repair_exports and has_archive:
            _, by_id = read_archive_shards(root)
            previous_ids = list(by_id.keys())
        elif has_archive:
            if (root / MANIFEST).exists():
                verify_manifest(root)
                previous_ids = _read_indexed_ids(root)
            else:
                previous_ids = validate_exports(root)['ids']
        work = root / WORK
        work.mkdir()
        _write_json(work / 'journal.json', {'state': 'preparing'})
        try:
            previous, stage = work / 'previous', work / 'staged'
            previous.mkdir()
            stage.mkdir()
            _copy_data(root, previous)
            _copy_data(previous, stage)
            if (stage / MANIFEST).exists():
                (stage / MANIFEST).unlink()
            yield stage
            hashes = _inventory(stage)
            # Fast path for status/queue-only updates when archive/index/feed are byte-identical to a verified root
            core_keys = lambda inv: {k: v for k, v in inv.items()
                                     if k.startswith('data/articles/') or k.startswith('data/index/') or k == 'data/feed.json'}
            if (not repair_exports and (root / MANIFEST).exists() and has_archive
                    and core_keys(hashes) == core_keys(before)):
                feed = _json(stage / 'data' / 'feed.json')
                for name, kind in [('seen_urls.json', list), ('retry_queue.json', dict), ('backfill_queue.json', dict)]:
                    if (stage / name).exists():
                        _require(isinstance(_json(stage / name), kind), f'invalid {name}')
                status_path = stage / 'data' / 'status.json'
                if status_path.exists():
                    status = _json(status_path)
                    _require(isinstance(status, dict), 'invalid status')
                    _require(status.get('total', feed['total']) == feed['total'], 'status total differs from archive')
                details = {'version': feed['version'], 'total': feed['total']}
            else:
                details = validate_exports(stage, previous_ids=previous_ids)
                hashes = _inventory(stage)
            _write_json(stage / MANIFEST, {
                'schema': 1, 'version': details['version'], 'total': details['total'], 'files': hashes,
            })
            _require(_inventory(root) == before, 'data changed while batch was being prepared')
            after = {**hashes, MANIFEST: hashlib.sha256((stage / MANIFEST).read_bytes()).hexdigest()}
            removed = set(before) - set(after)
            if not allow_remove:
                _require(not removed, f'batch unexpectedly removed data files: {sorted(removed)[:5]}')
            changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
            journal = {'state': 'applying', 'before': before, 'after': after, 'changed': changed}
            _write_json(work / 'journal.json', journal)
            for name in changed:
                if name in after:
                    _write_bytes(root / name, (stage / name).read_bytes(), temp_dir=work)
                elif (root / name).exists():
                    (root / name).unlink()
            verify_manifest(root)
            _write_json(work / 'journal.json', {**journal, 'state': 'complete'})
        except BaseException:
            _recover_locked(root)
            raise
        else:
            _recover_locked(root)


@contextmanager
def staged_cwd(root=None, *, repair_exports=False, allow_remove=False):
    before = Path.cwd()
    with data_batch(root or before, repair_exports=repair_exports, allow_remove=allow_remove) as stage:
        try:
            os.chdir(stage)
            yield stage
        finally:
            os.chdir(before)
