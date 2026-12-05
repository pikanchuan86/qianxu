#!/usr/bin/env python3
"""Validate a staged news batch and optionally commit and push it."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from data_transaction import recover_batch, validate_exports
from scripts import run_local_grok_update as runner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true', help='Commit and push validated data changes')
    parser.add_argument('--minimum', type=int, default=10, help='Minimum frontend article count')
    args = parser.parse_args()
    recover_batch(ROOT)
    summary = validate_exports(ROOT, require_manifest=True, minimum=args.minimum)
    if args.publish:
        ok = runner.push_changes()
        print(json.dumps({'published': ok, 'total': summary['total'], 'frontend': summary['frontend'], 'version': summary['version']}))
        return 0 if ok else 1
    print(json.dumps({'valid': True, 'total': summary['total'], 'frontend': summary['frontend'], 'version': summary['version']}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
