"""Local human review of a patch previously validated by the runner.

This tool never applies, commits, pushes, merges, or deploys a patch. Future
repository-writing integrations must call require_approval immediately before
acting and must also verify the target repository and base commit.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import server


def evidence_for(snapshot_id, patch):
    if not re.fullmatch(r'[a-f0-9]{64}', snapshot_id):
        raise ValueError('Invalid snapshot ID')
    server.check_patch(patch)
    attempt_key = server.digest([snapshot_id, patch])
    with server.db() as connection:
        row = connection.execute('SELECT data FROM attempts WHERE key=?', (attempt_key,)).fetchone()
    if not row:
        raise ValueError('This exact patch was not validated for that snapshot')
    evidence = json.loads(row[0])
    changed = evidence.get('changedFiles')
    owner, name = evidence.get('repoOwner'), evidence.get('repoName')
    policy = server.repository_policy(owner, name) if isinstance(owner, str) and isinstance(name, str) else None
    if (evidence.get('status') != 'complete' or evidence.get('snapshotId') != snapshot_id
            or evidence.get('patchApplied') is not True or evidence.get('testsPassed') is not True
            or type(evidence.get('checksRun')) is not int or evidence['checksRun'] < 1
            or not isinstance(evidence.get('testResults'), dict)
            or (policy and policy['requiredTestFile'] and evidence['testResults'].get('requiredTestPassed') is not True)
            or not re.fullmatch(r'[a-f0-9]{40}', evidence.get('baseCommit', ''))
            or not isinstance(changed, list) or not changed
            or not policy
            or any(not isinstance(path, str) or not server.permitted_patch_path(f'{owner}/{name}', path) for path in changed)):
        raise ValueError('Passing mandatory validation evidence is unavailable')
    return attempt_key, evidence


def record_approval(snapshot_id, patch, confirmation):
    attempt_key, evidence = evidence_for(snapshot_id, patch)
    patch_hash = hashlib.sha256(patch.encode('utf-8')).hexdigest()
    if confirmation != 'APPROVE ' + patch_hash[:12]:
        raise ValueError('Approval confirmation does not match the displayed patch')
    with server.db() as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS approvals (attempt_key TEXT PRIMARY KEY, patch_sha256 TEXT NOT NULL, base_commit TEXT NOT NULL, approved_at TEXT NOT NULL)')
        connection.execute("INSERT OR REPLACE INTO approvals VALUES (?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))",
                           (attempt_key, patch_hash, evidence['baseCommit']))
    return patch_hash


def require_approval(snapshot_id, patch, target_base_commit):
    attempt_key, evidence = evidence_for(snapshot_id, patch)
    if target_base_commit != evidence['baseCommit']:
        raise ValueError('Target base commit does not match the reviewed validation')
    patch_hash = hashlib.sha256(patch.encode('utf-8')).hexdigest()
    with server.db() as connection:
        present = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='approvals'").fetchone()
        if not present:
            raise ValueError('No local human approval exists')
        row = connection.execute('SELECT patch_sha256,base_commit FROM approvals WHERE attempt_key=?', (attempt_key,)).fetchone()
    if not row or row != (patch_hash, target_base_commit):
        raise ValueError('This exact patch and base commit have not been approved')
    return True


def main():
    parser = argparse.ArgumentParser(description='Review an existing validated patch locally; does not modify repositories.')
    parser.add_argument('action', choices=('review', 'verify'))
    parser.add_argument('--snapshot-id', required=True)
    parser.add_argument('--patch', required=True, help='Path to the exact patch text from the workflow result')
    parser.add_argument('--base-commit', help='Required when verifying approval')
    args = parser.parse_args()
    try:
        with Path(args.patch).open('r', encoding='utf-8', newline='') as source:
            patch = source.read(200001)
        _, evidence = evidence_for(args.snapshot_id, patch)
        if args.action == 'verify':
            if not args.base_commit:
                raise ValueError('--base-commit is required for verification')
            require_approval(args.snapshot_id, patch, args.base_commit)
            print('Approved patch and base commit verified. No repository action was taken.')
            return
        if not sys.stdin.isatty():
            raise ValueError('Review requires an interactive local terminal')
        patch_hash = hashlib.sha256(patch.encode('utf-8')).hexdigest()
        print('Repository:', evidence['repoOwner'] + '/' + evidence['repoName'])
        print('Base commit:', evidence['baseCommit'])
        print('Changed files:', ', '.join(evidence['changedFiles']))
        print('Configured checks passed:', evidence['checksRun'])
        print('Patch SHA-256:', patch_hash)
        print('\nReview the exact patch below before approving:\n')
        print(patch)
        confirmation = input('\nType APPROVE ' + patch_hash[:12] + ' to record approval, or press Enter to stop: ')
        record_approval(args.snapshot_id, patch, confirmation)
        print('Approval recorded locally. No repository action was taken.')
    except (ValueError, OSError, UnicodeError) as exc:
        print('Review not completed:', str(exc), file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()

