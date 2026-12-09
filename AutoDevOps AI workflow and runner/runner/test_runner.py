import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import server
import sanitize_history

PATCH = 'diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-value = 1\n+value = 2\n'
ISSUE = {'repoOwner': 'peddishiva', 'repoName': 'AutoDevOps_AI-Automation_dummy', 'baseBranch': 'main',
         'issueNumber': 1, 'title': 'Fix value', 'body': '', 'requestId': 'fixture-1'}


class PolicyTests(unittest.TestCase):
    def test_audit_log_does_not_include_untrusted_values(self):
        stream = io.StringIO()
        with redirect_stdout(stream):
            server.audit_request('/bad?token=SYNTHETIC_PRIVATE_MARKER', 401, 0.123)
        event = json.loads(stream.getvalue())
        self.assertEqual(event['operation'], 'unknown')
        self.assertEqual(event['httpStatus'], 401)
        self.assertEqual(set(event), {'event', 'time', 'operation', 'httpStatus', 'durationMs'})
        self.assertNotIn('SYNTHETIC_PRIVATE_MARKER', stream.getvalue())

    def test_repository_not_in_allowlist_is_rejected(self):
        with self.assertRaises(server.Problem):
            server.check_issue({**ISSUE, 'repoOwner': 'someone-else'})

    def test_an_explicitly_configured_owner_and_repository_is_accepted(self):
        custom = {'allowedFiles': frozenset({'src/app.js'}), 'newTestDirectory': 'test',
                  'newTestSuffix': '.test.js', 'requiredTestFile': ''}
        with patch.dict(server.REPOSITORY_POLICIES, {'another-user/sample': custom}):
            self.assertIsInstance(server.check_issue({**ISSUE, 'repoOwner': 'another-user', 'repoName': 'sample'}), str)
            self.assertTrue(server.permitted_patch_path('another-user/sample', 'src/app.js'))
            self.assertTrue(server.permitted_patch_path('another-user/sample', 'test/new.test.js'))

    def test_unapproved_repository_under_allowed_owner_is_rejected(self):
        with self.assertRaises(server.Problem) as error:
            server.check_issue({**ISSUE, 'repoName': 'unapproved'})
        self.assertEqual(error.exception.status, 403)

    def test_only_explicitly_approved_files_are_permitted(self):
        repo = ISSUE['repoOwner'] + '/' + ISSUE['repoName']
        self.assertTrue(server.permitted_patch_path(repo, 'validation-demo/index.js'))
        self.assertTrue(server.permitted_patch_path(repo, 'validation-demo/test/new.test.js'))
        for path in ('validation-demo/config.json', 'validation-demo/.env', 'validation-demo/test/foo.test.ts', 'validation-demo/test/deep/new.test.js'):
            with self.subTest(path=path):
                self.assertFalse(server.permitted_patch_path(repo, path))

    def test_path_traversal_is_rejected(self):
        for name in ('../outside.py', '/outside.py', '.github/workflows/ci.yml', '.env', '.npmrc', '.agents/skills/a.md', '.codex/config.toml', 'AGENTS.md', 'infra/main.tf'):
            with self.subTest(name=name), self.assertRaises(server.Problem):
                server.check_patch(PATCH.replace('app.py', name))

    def test_normal_source_patch_is_accepted(self):
        self.assertIn('app.py', server.check_patch(PATCH))

    def test_symbolic_link_patch_is_rejected(self):
        with self.assertRaises(server.Problem):
            server.check_patch(PATCH.replace('--- a/app.py', 'new file mode 120000\n--- a/app.py'))

    def test_archive_traversal_is_rejected(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as bundle:
            info = tarfile.TarInfo('repo/../outside')
            info.size = 1
            bundle.addfile(info, io.BytesIO(b'x'))
        with tempfile.TemporaryDirectory() as temporary, self.assertRaises(server.Problem):
            server.unpack_source(stream.getvalue(), Path(temporary))

    def test_protected_files_do_not_enter_snapshot(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as bundle:
            for path, contents in [('repo/validation-demo/index.js', b'code'),
                                   ('repo/validation-demo/.env', b'secret'),
                                   ('repo/.github/workflows/ci.yml', b'policy')]:
                info = tarfile.TarInfo(path)
                info.size = len(contents)
                bundle.addfile(info, io.BytesIO(contents))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server.unpack_source(stream.getvalue(), root)
            self.assertTrue((root / 'validation-demo/index.js').exists())
            self.assertFalse((root / 'validation-demo/.env').exists())
            self.assertFalse((root / '.github/workflows/ci.yml').exists())

    def test_old_snapshot_protected_files_are_not_staged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / '.env').write_text('private')
            (root / 'app.py').write_text('code')
            archive = server.container_archive(root, PATCH)
            with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
                self.assertIn('repo/app.py', bundle.getnames())
                self.assertNotIn('repo/.env', bundle.getnames())


class HttpSecurityTests(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.token = 'test-only-token'
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def post(self, path, body, token=None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-Runner-Token'] = token
        request = urllib.request.Request(
            'http://127.0.0.1:' + str(self.httpd.server_port) + path,
            data=json.dumps(body).encode(), headers=headers, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_missing_and_wrong_tokens_are_rejected(self):
        for token in (None, 'wrong-token'):
            with self.subTest(token=token):
                status, result = self.post('/context', ISSUE, token)
                self.assertEqual(status, 401)
                self.assertEqual(result, {'error': 'Unauthorized'})

    def test_readiness_fails_closed_when_docker_is_unavailable(self):
        url = 'http://127.0.0.1:' + str(self.httpd.server_port) + '/ready'
        with patch.object(server, 'docker', return_value=b'fixture'):
            with urllib.request.urlopen(url, timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())['status'], 'ready')
        with patch.object(server, 'docker', side_effect=RuntimeError('SYNTHETIC_SECRET')):
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(url, timeout=5)
            self.assertEqual(error.exception.code, 503)
            self.assertNotIn('SYNTHETIC_SECRET', error.exception.read().decode())

    def test_second_runner_cannot_bind_the_same_port(self):
        first = server.ExclusiveHTTPServer(('127.0.0.1', 0), server.Handler)
        try:
            with self.assertRaises(OSError):
                server.ExclusiveHTTPServer(first.server_address, server.Handler)
        finally:
            first.server_close()

    def test_http_audit_never_logs_headers_body_or_query(self):
        finished = threading.Event()
        stream = io.StringIO()
        original_audit = server.audit_request
        def capture(path, status, elapsed):
            with redirect_stdout(stream):
                original_audit(path, status, elapsed)
            finished.set()
        with patch.object(server, 'audit_request', side_effect=capture):
            status, _ = self.post('/validate?SYNTHETIC_QUERY_SECRET',
                                  {'value': 'SYNTHETIC_BODY_SECRET'}, 'SYNTHETIC_HEADER_SECRET')
            self.assertTrue(finished.wait(5))
        self.assertEqual(status, 401)
        event = json.loads(stream.getvalue())
        self.assertEqual(event['operation'], 'unknown')
        self.assertEqual(event['httpStatus'], 401)
        self.assertNotIn('SYNTHETIC_', stream.getvalue())

    def test_unapproved_repository_rejected_before_download(self):
        with patch.object(server, 'download', side_effect=AssertionError('must not download')):
            status, result = self.post('/context', {**ISSUE, 'repoName': 'unapproved'}, self.httpd.token)
        self.assertEqual(status, 403)
        self.assertEqual(result, {'error': 'Repository is not allowed'})

    def test_protected_patch_rejected_before_container(self):
        with patch.object(server, 'docker', side_effect=AssertionError('must not execute')):
            status, result = self.post('/validate', {**ISSUE, 'patch': PATCH.replace('app.py', '.github/workflows/ci.yml')}, self.httpd.token)
        self.assertEqual(status, 403)
        self.assertEqual(result, {'error': 'Protected or unsafe patch path'})

    def test_unapproved_patch_path_rejected_before_container(self):
        with patch.object(server, 'docker', side_effect=AssertionError('must not execute')):
            status, result = self.post('/validate', {**ISSUE, 'patch': PATCH}, self.httpd.token)
        self.assertEqual(status, 403)
        self.assertEqual(result, {'error': 'Patch path is outside the approved repository scope'})

    def test_unapproved_file_within_directory_rejected_before_container(self):
        bad_patch = PATCH.replace('app.py', 'validation-demo/config.json')
        with patch.object(server, 'docker', side_effect=AssertionError('must not execute')):
            status, result = self.post('/validate', {**ISSUE, 'patch': bad_patch}, self.httpd.token)
        self.assertEqual(status, 403)
        self.assertEqual(result, {'error': 'Patch file is not explicitly approved'})

    def test_infrastructure_failure_has_error_http_status(self):
        for stage in ('infrastructure', 'runner'):
            with self.subTest(stage=stage), patch.object(server, 'validate', return_value={
                'status': 'complete', 'patchApplied': False, 'testsPassed': False, 'testResults': {'stage': stage}
            }):
                status, result = self.post('/validate', ISSUE, self.httpd.token)
                self.assertEqual(status, 502)
                self.assertEqual(result['testResults']['stage'], stage)

    def test_test_failure_remains_a_validation_result(self):
        with patch.object(server, 'validate', return_value={
            'status': 'complete', 'patchApplied': True, 'testsPassed': False, 'testResults': {'kind': 'node-test', 'exitCode': 1}
        }):
            status, result = self.post('/validate', ISSUE, self.httpd.token)
        self.assertEqual(status, 200)
        self.assertFalse(result['testsPassed'])

    def test_invalid_validation_evidence_is_rejected(self):
        invalid_results = [
            {},
            {'status': 'complete', 'patchApplied': True, 'testsPassed': True, 'testResults': {}},
            {'status': 'complete', 'patchApplied': False, 'testsPassed': True, 'checksRun': 1, 'testResults': {}},
            {'status': 'complete', 'patchApplied': True, 'testsPassed': 'true', 'testResults': {}},
        ]
        for invalid in invalid_results:
            with self.subTest(invalid=invalid), patch.object(server, 'validate', return_value=invalid):
                status, result = self.post('/validate', ISSUE, self.httpd.token)
                self.assertEqual(status, 502)
                self.assertEqual(result, {'error': 'Invalid sandbox validation response'})


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.previous = server.STATE
        server.STATE = Path(self.temporary.name)
        fixture_policy = {'allowedFiles': frozenset({'app.py'}), 'newTestDirectory': 'tests',
                          'newTestSuffix': '.test.py', 'requiredTestFile': ''}
        self.policy = patch.dict(server.REPOSITORY_POLICIES, {'peddishiva/autodevops_ai-automation_dummy': fixture_policy})
        self.policy.start()
        self.file_policy = patch.object(server, 'permitted_patch_path', return_value=True)
        self.file_policy.start()
        server.initialize()

    def tearDown(self):
        self.file_policy.stop()
        self.policy.stop()
        server.STATE = self.previous
        self.temporary.cleanup()

    def seed(self, expected=2):
        key = server.check_issue(ISSUE)
        source = server.STATE / key
        source.mkdir()
        (source / 'app.py').write_text('value = 1\n', newline='\n')
        (source / 'test_app.py').write_text('import unittest\nfrom app import value\nclass TestValue(unittest.TestCase):\n def test_value(self):\n  self.assertEqual(value, ' + str(expected) + ')\n', newline='\n')
        saved = {**ISSUE, 'baseCommit': 'a' * 40, 'snapshotId': key}
        with server.db() as connection:
            connection.execute('INSERT INTO contexts VALUES (?,?,?)', (key, 'fixture', json.dumps(saved)))
        return source

    def test_cached_attempt_does_not_execute_again(self):
        self.seed()
        key = server.check_issue(ISSUE)
        attempt_key = server.digest([key, PATCH])
        with server.db() as connection:
            connection.execute('INSERT INTO attempts VALUES (?,?)', (attempt_key, json.dumps({'status': 'complete', 'snapshotId': key, 'patchApplied': True, 'testsPassed': False, 'testResults': {'output': 'SENSITIVE_CACHED_OUTPUT_MARKER', 'error': 'SENSITIVE_CACHED_OUTPUT_MARKER'}})))
        with patch.object(server, 'docker', side_effect=AssertionError('must not execute')):
            result = server.validate({**ISSUE, 'patch': PATCH})
            self.assertTrue(result['cached'])
            self.assertNotIn('SENSITIVE_CACHED_OUTPUT_MARKER', json.dumps(result))

    def test_recovery_preserves_interrupted_attempt_and_refuses_replay(self):
        self.seed()
        key = server.check_issue(ISSUE)
        attempt_key = server.digest([key, PATCH])
        with server.db() as connection:
            connection.execute('INSERT INTO attempts VALUES (?,?)',
                               (attempt_key, json.dumps({'status': 'running', 'snapshotId': key})))
        self.assertEqual(server.mark_interrupted_attempts(), 1)
        self.assertEqual(server.mark_interrupted_attempts(), 0)
        with server.db() as connection:
            saved = json.loads(connection.execute('SELECT data FROM attempts WHERE key=?', (attempt_key,)).fetchone()[0])
        self.assertEqual(saved['status'], 'interrupted')
        with patch.object(server, 'docker', side_effect=AssertionError('must not replay')):
            with self.assertRaises(server.Problem) as error:
                server.validate({**ISSUE, 'patch': PATCH})
        self.assertEqual(error.exception.status, 409)

    def test_history_sanitization_preserves_records_and_rejects_active_work(self):
        with server.db() as connection:
            connection.execute('INSERT INTO attempts VALUES (?,?)', ('old', json.dumps({'status': 'complete', 'snapshotId': 'snapshot', 'testResults': {'output': 'RAW_PRIVATE_MARKER', 'exitCode': 1}})))
        summary = sanitize_history.sanitize_database(server.STATE / 'requests.sqlite')
        self.assertEqual(summary['recordsUpdated'], 1)
        with server.db() as connection:
            data = connection.execute('SELECT data FROM attempts WHERE key=?', ('old',)).fetchone()[0]
            connection.execute('INSERT INTO attempts VALUES (?,?)', ('active', json.dumps({'status': 'running'})))
        self.assertNotIn('RAW_PRIVATE_MARKER', data)
        self.assertEqual(json.loads(data)['testResults']['exitCode'], 1)
        with self.assertRaises(RuntimeError):
            sanitize_history.sanitize_database(server.STATE / 'requests.sqlite')

    def test_context_metadata_mismatch_is_rejected(self):
        self.seed()
        with self.assertRaises(server.Problem):
            server.validate({**ISSUE, 'issueNumber': 2, 'patch': PATCH})

    def test_existing_test_file_cannot_be_modified(self):
        self.seed()
        test_patch = PATCH.replace('app.py', 'test_app.py')
        with self.assertRaises(server.Problem) as error:
            server.validate({**ISSUE, 'patch': test_patch})
        self.assertEqual(error.exception.status, 403)

    def test_new_test_file_is_not_classified_as_existing(self):
        source = self.seed()
        self.assertTrue(server.is_test_file('tests/new.test.js'))
        self.assertFalse((source / 'tests/new.test.js').exists())

    def test_cached_snapshot_missing_required_test_is_rejected(self):
        self.seed()
        required_policy = {'allowedFiles': frozenset({'app.py'}), 'newTestDirectory': 'tests',
                           'newTestSuffix': '.test.py', 'requiredTestFile': 'validation-demo/test/add.test.js'}
        with patch.dict(server.REPOSITORY_POLICIES, {'peddishiva/autodevops_ai-automation_dummy': required_policy}):
            with self.assertRaises(server.Problem) as error:
                server.validate({**ISSUE, 'patch': PATCH})
        self.assertEqual(error.exception.status, 422)

    def test_duplicate_workflow_is_rejected_but_transport_retry_is_cached(self):
        key = server.check_issue(ISSUE)
        fingerprint = server.digest({k: ISSUE.get(k) for k in ('repoOwner', 'repoName', 'baseBranch', 'issueNumber', 'title', 'body')})
        saved = {**ISSUE, 'workflowExecutionId': '100'}
        with server.db() as connection:
            connection.execute('INSERT INTO contexts VALUES (?,?,?)', (key, fingerprint, json.dumps(saved)))
        with patch.object(server, 'download', side_effect=AssertionError('must not download')):
            self.assertEqual(server.context({**ISSUE, 'executionId': '100'}), saved)
            with self.assertRaises(server.Problem):
                server.context({**ISSUE, 'executionId': '101'})

    def test_concurrent_context_retries_share_one_snapshot(self):
        barrier = threading.Barrier(2)
        def call():
            barrier.wait(timeout=5)
            return server.context({**ISSUE, 'executionId': '100'})
        def download_fixture(url):
            return json.dumps({'sha': 'a' * 40}).encode() if '/commits/' in url else b'fixture archive'
        def unpack_fixture(_archive, target):
            (target / 'app.py').write_text('value = 1\n')
        with patch.object(server, 'download', side_effect=download_fixture) as download, \
             patch.object(server, 'unpack_source', side_effect=unpack_fixture), \
             ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: call(), range(2)))
        self.assertEqual(download.call_count, 2)  # One commit lookup and one archive.
        self.assertEqual(results[0]['snapshotId'], results[1]['snapshotId'])
        self.assertEqual(results[0]['baseCommit'], results[1]['baseCommit'])
        with server.db() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM contexts').fetchone()[0], 1)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_real_isolated_pass_and_cache(self):
        source = self.seed()
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertTrue(result['patchApplied'], result)
        self.assertEqual(result['baseCommit'], 'a' * 40)
        self.assertEqual(result['changedFiles'], ['app.py'])
        self.assertEqual((source / 'app.py').read_text(), 'value = 1\n')
        self.assertTrue(server.validate({**ISSUE, 'patch': PATCH})['cached'])

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_real_test_failure_is_not_success(self):
        self.seed(expected=99)
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['patchApplied'], result)
        self.assertFalse(result['testsPassed'], result)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_no_tests_is_not_success(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['patchApplied'], result)
        self.assertFalse(result['testsPassed'], result)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_incorrect_hunk_counts_are_recounted(self):
        self.seed()
        malformed_counts = PATCH.replace('@@ -1 +1 @@', '@@ -1,99 +1,99 @@')
        result = server.validate({**ISSUE, 'patch': malformed_counts})
        self.assertTrue(result['testsPassed'], result)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_recount_still_rejects_wrong_source_context(self):
        self.seed()
        bad_context = PATCH.replace('-value = 1', '-value = 999')
        result = server.validate({**ISSUE, 'patch': bad_context})
        self.assertFalse(result['patchApplied'], result)
        self.assertFalse(result['testsPassed'], result)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_plain_multifile_diff_with_wrong_counts(self):
        source = self.seed()
        (source / 'other.py').write_text('value = 1\n', newline='\n')
        (source / 'test_other.py').write_text('import unittest\nfrom other import value\nclass TestOther(unittest.TestCase):\n def test_other(self):\n  self.assertEqual(value, 2)\n', newline='\n')
        first = PATCH.split('\n', 1)[1].replace('@@ -1 +1 @@', '@@ -1,99 +1,99 @@')
        second = first.replace('app.py', 'other.py')
        result = server.validate({**ISSUE, 'patch': first + second})
        self.assertTrue(result['testsPassed'], result)
        self.assertEqual(result['checksRun'], 2)
        self.assertEqual(result['changedFiles'], ['app.py', 'other.py'])

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_repair_attempt_starts_from_same_clean_snapshot(self):
        source = self.seed()
        first = server.validate({**ISSUE, 'patch': PATCH.replace('+value = 2', '+value = 3')})
        second = server.validate({**ISSUE, 'patch': PATCH})
        self.assertFalse(first['testsPassed'])
        self.assertTrue(second['testsPassed'], second)
        self.assertEqual(first['baseCommit'], second['baseCommit'])
        self.assertEqual(first['snapshotId'], second['snapshotId'])
        self.assertEqual(second['attempt'], 2)
        self.assertEqual((source / 'app.py').read_text(), 'value = 1\n')

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_container_is_nonroot_offline_and_has_no_host_socket(self):
        source = self.seed()
        (source / 'test_isolation.py').write_text('''import unittest, os, socket
class Isolation(unittest.TestCase):
 def test_nonroot(self):
  self.assertNotEqual(os.getuid(), 0)
 def test_no_docker_socket(self):
  self.assertFalse(os.path.exists('/var/run/docker.sock'))
 def test_offline(self):
  with self.assertRaises(OSError):
   socket.create_connection(('1.1.1.1', 443), timeout=0.3)
 def test_no_runner_secret(self):
  self.assertNotIn('X_RUNNER_TOKEN', os.environ)
 def test_root_is_readonly(self):
  with self.assertRaises(OSError):
   open('/etc/autodevops-fixture', 'w')
''', newline='\n')
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertEqual(result['checksRun'], 6)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_node_builtin_tests(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        (source / 'app.test.cjs').write_text("const test = require('node:test'); const assert = require('node:assert/strict'); test('fixture', () => assert.equal(2, 2));", newline='\n')
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertEqual(result['testResults']['kind'], 'node-test')

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_node_early_exit_does_not_count_as_a_pass(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        (source / 'exit.test.cjs').write_text('process.exit(0);\n', newline='\n')
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['patchApplied'])
        self.assertFalse(result['testsPassed'])
        self.assertEqual(result['checksRun'], 0)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_node_test_output_cannot_spoof_summary(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        (source / 'app.test.cjs').write_text("require('node:test')('fixture',()=>{console.log('# tests 900\\nSYNTHETIC_PRIVATE_MARKER');});\n", newline='\n')
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertEqual(result['checksRun'], 1)
        self.assertNotIn('SYNTHETIC_PRIVATE_MARKER', json.dumps(result))

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_node_skipped_tests_are_not_counted_as_passes(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        (source / 'app.test.cjs').write_text("const t=require('node:test'); t('run',()=>{}); t.skip('skip',()=>{}); t.todo('pending');\n", newline='\n')
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertEqual(result['checksRun'], 1)
        self.assertEqual(result['testResults']['skipped'], 1)
        self.assertEqual(result['testResults']['pending'], 1)

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_required_test_cannot_be_replaced_by_an_unrelated_pass(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        required = source / 'validation-demo/test/add.test.js'
        required.parent.mkdir(parents=True)
        required.write_text('process.exit(0);\n', newline='\n')
        (source / 'other.test.cjs').write_text("require('node:test')('other',()=>{});\n", newline='\n')
        required_policy = {'allowedFiles': frozenset({'app.py'}), 'newTestDirectory': 'tests',
                           'newTestSuffix': '.test.py', 'requiredTestFile': 'validation-demo/test/add.test.js'}
        with patch.dict(server.REPOSITORY_POLICIES, {'peddishiva/autodevops_ai-automation_dummy': required_policy}):
            result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['patchApplied'])
        self.assertFalse(result['testsPassed'])
        self.assertFalse(result['testResults']['requiredTestPassed'])

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_required_test_must_actually_pass(self):
        source = self.seed()
        (source / 'test_app.py').unlink()
        required = source / 'validation-demo/test/add.test.js'
        required.parent.mkdir(parents=True)
        required.write_text("require('node:test')('required',()=>{});\n", newline='\n')
        required_policy = {'allowedFiles': frozenset({'app.py'}), 'newTestDirectory': 'tests',
                           'newTestSuffix': '.test.py', 'requiredTestFile': 'validation-demo/test/add.test.js'}
        with patch.dict(server.REPOSITORY_POLICIES, {'peddishiva/autodevops_ai-automation_dummy': required_policy}):
            result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertTrue(result['testResults']['requiredTestPassed'])

    @unittest.skipUnless(os.environ.get('RUN_DOCKER_TESTS') == '1', 'Docker integration opt-in')
    def test_untrusted_test_output_is_not_returned(self):
        source = self.seed()
        marker = 'SENSITIVE_TEST_OUTPUT_MARKER'
        (source / 'test_app.py').write_text('import unittest\nfrom app import value\nclass TestValue(unittest.TestCase):\n def test_value(self):\n  print("' + marker + '")\n  self.assertEqual(value, 2)\n', newline='\n')
        result = server.validate({**ISSUE, 'patch': PATCH})
        self.assertTrue(result['testsPassed'], result)
        self.assertNotIn(marker, json.dumps(result))


if __name__ == '__main__':
    unittest.main()

