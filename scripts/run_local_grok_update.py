#!/usr/bin/env python3
"""Run and publish AI Daily through the local model router with batch validation."""

import fcntl
import io
import json
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request


CODE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CODE_ROOT))
from data_transaction import (
    BatchValidationError,
    DATA_FILES,
    recover_batch,
    staged_cwd,
    transaction_lock,
    validate_exports,
    verify_manifest,
)

REPO_URL = os.environ.get("AID_REPO_URL", "")
REPO_DIR = CODE_ROOT
RUNNER_ROOT = REPO_DIR.parent
PRODUCTION_REPO = Path(os.environ.get("AID_PRODUCTION_REPO", str(CODE_ROOT)))
LOCK_FILE = (
    Path(os.environ.get("AID_LOCK_FILE", "/tmp/ai-daily-update.lock"))
    if REPO_DIR.resolve() == PRODUCTION_REPO.resolve()
    else REPO_DIR / '.runner.lock'
)
LOCAL_API_BASE = os.environ.get("LOCAL_API_BASE", "http://127.0.0.1:8799")
MANAGED_MODEL = os.environ.get("AID_MANAGED_MODEL", "local-model")
MODEL_SERVICE = os.environ.get("AID_MODEL_SERVICE", "ai.local-mlx.server")
MODEL_PLIST = Path.home() / 'Library/LaunchAgents' / (MODEL_SERVICE + '.plist')
LOCAL_MODEL = os.environ.get("LOCAL_MODEL", MANAGED_MODEL)
LOCAL_MODEL_LABEL = os.environ.get("LOCAL_MODEL_LABEL", "local-llm")
TOKENS_PATH = Path(os.environ.get("AID_TOKENS_PATH", str(Path.home() / ".config/ai-daily/tokens.json")))
LOCAL_TOKEN_LABEL = os.environ.get("AID_LOCAL_TOKEN_LABEL", "ai-daily")


def log(message, **fields):
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "message": message,
        **fields,
    }
    print(json.dumps(row, ensure_ascii=False), flush=True)


def run(args, timeout=None, **kwargs):
    return subprocess.run(args, check=True, text=True, timeout=timeout, **kwargs)


def _verify_live_fast(root, *, minimum=0):
    if (Path(root) / 'data' / 'batch.json').exists():
        return verify_manifest(root, minimum=minimum)
    return validate_exports(root, minimum=minimum)


def _ahead_of_origin():
    try:
        out = subprocess.check_output(
            ['/usr/bin/git', 'rev-list', '--count', 'origin/main..HEAD'],
            cwd=REPO_DIR, text=True, stderr=subprocess.DEVNULL,
        ).strip()
        return int(out)
    except Exception:
        return 1


def validate_git_revision(revision, *, require_manifest=False, minimum=10):
    """Validate immutable Git content, rather than the mutable working directory."""
    resolved = subprocess.check_output(
        ['/usr/bin/git', 'rev-parse', '--verify', revision], cwd=REPO_DIR, text=True
    ).strip()
    names = subprocess.check_output(
        ['/usr/bin/git', 'ls-tree', '--name-only', '-z', resolved, '--', *DATA_FILES],
        cwd=REPO_DIR,
    ).decode().rstrip('\0').split('\0')
    if names == ['']:
        raise BatchValidationError('Git revision contains no news data')
    archive = subprocess.check_output(
        ['/usr/bin/git', 'archive', resolved, '--', *names], cwd=REPO_DIR
    )
    with tempfile.TemporaryDirectory(prefix='ai-daily-git-verify-') as directory:
        snapshot = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as tar:
            for member in tar.getmembers():
                path = Path(member.name)
                if (
                    path.is_absolute()
                    or '..' in path.parts
                    or path.parts[0] not in DATA_FILES
                    or not (member.isdir() or member.isfile())
                ):
                    raise BatchValidationError('unsafe file in Git data snapshot')
                target = snapshot / path
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(member) as source:
                        target.write_bytes(source.read())
        result = validate_exports(snapshot, require_manifest=require_manifest, minimum=minimum)
    return {**result, 'revision': resolved}


def sync_remote():
    with transaction_lock(REPO_DIR):
        _sync_remote_locked()


def _sync_remote_locked():
    run(["/usr/bin/git", "fetch", "origin", "main", "--quiet"], cwd=REPO_DIR, timeout=20)
    try:
        run(["/usr/bin/git", "merge", "--no-edit", "origin/main"], cwd=REPO_DIR, timeout=15)
    except subprocess.CalledProcessError:
        merge = subprocess.run(
            ["/usr/bin/git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
            cwd=REPO_DIR,
            capture_output=True,
        )
        if merge.returncode == 0:
            run(["/usr/bin/git", "merge", "--abort"], cwd=REPO_DIR, timeout=15)
        raise


def push_remote():
    with transaction_lock(REPO_DIR):
        return _push_remote_locked()


def _push_remote_locked(*, verified_tree=None):
    for attempt in range(3):
        revision = None
        if verified_tree:
            head_tree = subprocess.check_output(
                ['/usr/bin/git', 'rev-parse', '--verify', 'HEAD^{tree}'], cwd=REPO_DIR, text=True
            ).strip()
            if head_tree == verified_tree:
                revision = subprocess.check_output(
                    ['/usr/bin/git', 'rev-parse', '--verify', 'HEAD'], cwd=REPO_DIR, text=True
                ).strip()
        if revision is None:
            validate_exports(REPO_DIR)
            snapshot = validate_git_revision(
                'HEAD', require_manifest=(REPO_DIR / 'data/batch.json').exists()
            )
            revision = snapshot['revision']
        try:
            run(
                ["/usr/bin/git", "push", "origin", revision + ":refs/heads/main", "--quiet"],
                cwd=REPO_DIR,
                timeout=35,
            )
            return True
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            log("git_push_retry", attempt=attempt + 1, error=str(exc)[:300])
            verified_tree = None
            if attempt < 2:
                try:
                    _sync_remote_locked()
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as sync_error:
                    log("git_sync_failed", error=str(sync_error)[:300])
                time.sleep(2 ** (attempt + 1))
    log("data_pending_publish", action="retry_next_scheduled_run")
    return False


def ensure_repo():
    RUNNER_ROOT.mkdir(parents=True, exist_ok=True)
    if not (REPO_DIR / ".git").is_dir():
        raise RuntimeError('runner must run from its existing production checkout')
    recover_batch(REPO_DIR)
    _verify_live_fast(REPO_DIR)
    status = subprocess.check_output(
        ["/usr/bin/git", "status", "--porcelain"], cwd=REPO_DIR, text=True
    )
    if status:
        paths = {line[3:] for line in status.splitlines() if len(line) > 3}
        unknown = {p for p in paths if p not in DATA_FILES and not p.startswith('data/')}
        if unknown:
            raise RuntimeError(f"runner repository has unknown changes: {sorted(unknown)}")
        log("recovering_pending_data_files", files=sorted(paths))
        push_changes()
    try:
        sync_remote()
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        log("git_sync_failed", error=str(exc)[:300])
    if _ahead_of_origin() > 0:
        push_remote()


def read_local_key():
    """本机 API 的 token。缺失时返回空串,让 enrich_news.py 用 401 显式失败。"""
    try:
        entries = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
        for entry in entries:
            if entry.get("label") == LOCAL_TOKEN_LABEL:
                return entry.get("token", "")
    except Exception as exc:
        log("local_key_unreadable", error=str(exc))
    return ""


def local_api_ready():
    """Check the configured local endpoint without invoking generation."""
    try:
        with urllib.request.urlopen(f"{LOCAL_API_BASE}/v1/models", timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_local_api(timeout=90):
    if local_api_ready():
        return True
    if (
        LOCAL_API_BASE.rstrip('/') != 'http://127.0.0.1:8799'
        or LOCAL_MODEL != MANAGED_MODEL
        or os.environ.get('AID_MODEL_AUTOSTART', '1') != '1'
    ):
        return False
    try:
        with MODEL_PLIST.open('rb') as handle:
            config = plistlib.load(handle)
        if config.get('Label') != MODEL_SERVICE or config.get('Disabled'):
            return False
        domain = f'gui/{os.getuid()}'
        disabled = run(['/bin/launchctl', 'print-disabled', domain], capture_output=True, timeout=5)
        if re.search(r'"' + re.escape(MODEL_SERVICE) + r'"\s*=>\s*(?:disabled|true)', disabled.stdout):
            log('model_recovery_skipped', reason='service_explicitly_disabled')
            return False
        state = subprocess.run(
            ['/bin/launchctl', 'print', domain + '/' + MODEL_SERVICE],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if state.returncode != 0:
            run(['/bin/launchctl', 'bootstrap', domain, str(MODEL_PLIST)], capture_output=True, timeout=10)
            action = 'bootstrap'
        elif re.search(r'\bstate\s*=\s*running\b', state.stdout):
            action = 'wait_for_startup'
        else:
            run(['/bin/launchctl', 'kickstart', domain + '/' + MODEL_SERVICE], capture_output=True, timeout=10)
            action = 'kickstart'
        log('model_recovery_started', service=MODEL_SERVICE, action=action)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if local_api_ready():
                log('model_recovered', service=MODEL_SERVICE)
                return True
            time.sleep(2)
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.SubprocessError) as exc:
        log('model_recovery_failed', error=type(exc).__name__)
        return False
    log('model_recovery_failed', error='startup_timeout')
    return False


def wait_for_port(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError("Local proxy did not start")


def frontend_count():
    feed = json.loads((REPO_DIR / "data" / "feed.json").read_text(encoding="utf-8"))
    return len(feed.get("items") or [])


def _auto_gc():
    try:
        subprocess.run(
            ["/usr/bin/git", "gc", "--auto", "--quiet"],
            cwd=REPO_DIR,
            timeout=60,
            check=False,
        )
    except Exception:
        pass


def push_changes():
    with transaction_lock(REPO_DIR):
        return _push_changes_locked()


def _push_changes_locked():
    changes = subprocess.check_output(
        ["/usr/bin/git", "status", "--porcelain", "--", *DATA_FILES], cwd=REPO_DIR, text=True
    )
    if not changes.strip():
        log("no_data_changes")
        return True
    batch = verify_manifest(REPO_DIR, minimum=10)
    count = batch['frontend']
    add_targets = [name for name in DATA_FILES if (REPO_DIR / name).exists()]
    run(["/usr/bin/git", "add", "-A", "--", *add_targets], cwd=REPO_DIR)
    tree = subprocess.check_output(['/usr/bin/git', 'write-tree'], cwd=REPO_DIR, text=True).strip()
    validate_git_revision(tree, require_manifest=True, minimum=10)
    run(
        [
            "/usr/bin/git",
            "-c", "user.name=ai-daily-grok[bot]",
            "-c", "user.email=ai-daily-grok@users.noreply.github.com",
            "commit",
            "-m", os.environ.get('AID_DATA_COMMIT_MESSAGE', f"chore: 本机 {LOCAL_MODEL_LABEL} 自动更新新闻"),
        ],
        cwd=REPO_DIR,
    )
    if not _push_remote_locked(verified_tree=tree):
        return False
    head = subprocess.check_output(
        ["/usr/bin/git", "rev-parse", "--short", "HEAD"], cwd=REPO_DIR, text=True
    ).strip()
    log("data_pushed", head=head, frontend_count=count)
    _auto_gc()
    return True


def write_failure_status(error):
    from news_export import read_json, write_status
    recover_batch(REPO_DIR)
    with staged_cwd(REPO_DIR):
        status = read_json('data/status.json', {})
        write_status(
            error=error,
            pending=status.get('pendingRetries', 0),
            exhausted=status.get('exhaustedRetries', 0),
            review=status.get('pendingReview', 0),
        )


def main():
    if REPO_DIR.resolve() != PRODUCTION_REPO.resolve():
        raise RuntimeError('isolated checkout: production runner is disabled; use regression tests')
    with LOCK_FILE.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("already_running")
            return 0

        ensure_repo()
        if not ensure_local_api():
            log("local_api_unavailable", url=LOCAL_API_BASE)
            write_failure_status('model_unavailable')
            push_changes()
            return 1
        env = os.environ.copy()
        env.update({
            "ENRICH_PROVIDER": "local",
            "LOCAL_URL": f"{LOCAL_API_BASE}/v1/chat/completions",
            "LOCAL_KEY": read_local_key(),
            "LOCAL_MODEL": LOCAL_MODEL,
            "PYTHONUNBUFFERED": "1",
        })
        log("enrichment_started", provider="local", model=LOCAL_MODEL_LABEL)
        try:
            run([sys.executable, "enrich_news.py"], cwd=REPO_DIR, env=env, timeout=540)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            write_failure_status('update_failed')
            push_changes()
            return 1
        return 0 if push_changes() else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log("failed", error=str(exc))
        raise SystemExit(1)
