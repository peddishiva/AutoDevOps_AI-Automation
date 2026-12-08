"""Replace historical raw runner test output with safe structured summaries.

This operation is irreversible. Run only with explicit user authorization.
"""
import json
import sqlite3
import sys
from pathlib import Path

from server import safe_test_results


def sanitize_database(path):
    connection = sqlite3.connect(str(path), timeout=30)
    try:
        connection.execute('PRAGMA secure_delete=ON')
        connection.execute('BEGIN IMMEDIATE')
        rows = connection.execute('SELECT key, data FROM attempts').fetchall()
        if any(json.loads(data).get('status') == 'running' for _, data in rows):
            raise RuntimeError('A runner attempt is active or interrupted; no records were changed.')
        changed = 0
        for key, data in rows:
            item = json.loads(data)
            evidence = item.get('testResults')
            if isinstance(evidence, dict) and any(field in evidence for field in ('output', 'error')):
                item['testResults'] = safe_test_results(evidence)
                connection.execute('UPDATE attempts SET data=? WHERE key=?', (json.dumps(item), key))
                changed += 1
        connection.commit()
        # Remove remnants from freelist pages and checkpoint old WAL frames.
        connection.execute('VACUUM')
        checkpoint = connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        if checkpoint and checkpoint[0] != 0:
            raise RuntimeError('Records were updated, but WAL truncation was blocked; retry after other database readers close.')
        return {'recordsUpdated': changed, 'recordsRetained': len(rows), 'walCheckpointBusy': checkpoint[0] if checkpoint else None}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


if __name__ == '__main__':
    database = Path(__file__).resolve().parent / '.state' / 'requests.sqlite'
    if len(sys.argv) != 2 or sys.argv[1] != '--confirm':
        raise SystemExit('Explicit --confirm required; historical output will be removed.')
    print(json.dumps(sanitize_database(database)))
