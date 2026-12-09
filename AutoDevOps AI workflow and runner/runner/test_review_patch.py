import json
from pathlib import Path
import tempfile
import unittest

import review_patch
import server

PATCH = 'diff --git a/validation-demo/index.js b/validation-demo/index.js\n--- a/validation-demo/index.js\n+++ b/validation-demo/index.js\n@@ -1 +1 @@\n-old\n+new\n'
SNAPSHOT = 'a' * 64
BASE = 'b' * 40


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.previous = server.STATE
        server.STATE = Path(self.temporary.name)
        server.initialize()
        self.key = server.digest([SNAPSHOT, PATCH])
        self.evidence = {'status': 'complete', 'snapshotId': SNAPSHOT, 'baseCommit': BASE,
                         'repoOwner': 'peddishiva', 'repoName': 'AutoDevOps_AI-Automation_dummy',
                         'patchApplied': True, 'testsPassed': True, 'checksRun': 1,
                         'changedFiles': ['validation-demo/index.js'],
                         'testResults': {'requiredTestPassed': True}}
        with server.db() as connection:
            connection.execute('INSERT INTO attempts VALUES (?,?)', (self.key, json.dumps(self.evidence)))

    def tearDown(self):
        server.STATE = self.previous
        self.temporary.cleanup()

    def test_exact_patch_and_base_require_local_approval(self):
        with self.assertRaises(ValueError):
            review_patch.require_approval(SNAPSHOT, PATCH, BASE)
        patch_hash = review_patch.hashlib.sha256(PATCH.encode()).hexdigest()
        with self.assertRaises(ValueError):
            review_patch.record_approval(SNAPSHOT, PATCH, 'APPROVE wrong')
        review_patch.record_approval(SNAPSHOT, PATCH, 'APPROVE ' + patch_hash[:12])
        self.assertTrue(review_patch.require_approval(SNAPSHOT, PATCH, BASE))
        with self.assertRaises(ValueError):
            review_patch.require_approval(SNAPSHOT, PATCH, 'c' * 40)
        with self.assertRaises(ValueError):
            review_patch.require_approval(SNAPSHOT, PATCH.replace('+new', '+different'), BASE)

    def test_failed_or_missing_required_check_cannot_be_approved(self):
        self.evidence['testResults']['requiredTestPassed'] = False
        with server.db() as connection:
            connection.execute('UPDATE attempts SET data=? WHERE key=?', (json.dumps(self.evidence), self.key))
        with self.assertRaises(ValueError):
            review_patch.record_approval(SNAPSHOT, PATCH, 'APPROVE anything')

