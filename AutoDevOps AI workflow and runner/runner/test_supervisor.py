import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import supervisor


class SupervisorTests(unittest.TestCase):
    def test_only_allowlisted_events_are_accepted(self):
        valid = {'event': 'runner_request', 'time': '2026-12-05T08:00:00Z',
                 'operation': 'validate', 'httpStatus': 200, 'durationMs': 3}
        self.assertEqual(supervisor.safe_event(json.dumps(valid)), valid)
        self.assertIsNone(supervisor.safe_event(json.dumps({**valid, 'secret': 'SYNTHETIC_SECRET'})))
        self.assertIsNone(supervisor.safe_event(json.dumps({**valid, 'operation': 'SYNTHETIC_SECRET'})))
        self.assertIsNone(supervisor.safe_event('SYNTHETIC_SECRET'))

    def test_retention_only_deletes_expired_numbered_supervisor_logs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = root / (supervisor.LOG_NAME + '.1')
            recent = root / (supervisor.LOG_NAME + '.2')
            unrelated = root / 'service-audit-old.log'
            for path in (old, recent, unrelated):
                path.write_text('fixture')
            os.utime(old, (100, 100))
            os.utime(unrelated, (100, 100))
            supervisor.prune_logs(root, 7, now=700000)
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())
            self.assertTrue(unrelated.exists())

    def test_supervisor_records_only_safe_output_and_exits_on_failure(self):
        class FailingServer:
            def serve_forever(self):
                print('{"event":"runner_request","secret":"SYNTHETIC_SECRET"}')
                raise RuntimeError('fixture failure')
            def server_close(self):
                self.closed = True

        fixture = FailingServer()
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(supervisor, 'STATE', Path(temporary)), \
                 patch.object(supervisor.server, 'ExclusiveHTTPServer', return_value=fixture), \
                 patch.object(supervisor.server, 'initialize', return_value='fixture'), \
                 patch.object(supervisor.server, 'mark_interrupted_attempts', return_value=0):
                with self.assertRaises(RuntimeError):
                    supervisor.run(30)
            output = (Path(temporary) / supervisor.LOG_NAME).read_text()
            self.assertIn('service_started', output)
            self.assertNotIn('SYNTHETIC_SECRET', output)
            self.assertIn('service_failed', output)
            self.assertTrue(fixture.closed)

    def test_log_rotates_on_date_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / supervisor.LOG_NAME
            handler = supervisor.DailySizeRotatingHandler(path)
            try:
                handler.emit(logging.makeLogRecord({'msg': 'first'}))
                handler.current_day = '2000-01-01'
                handler.emit(logging.makeLogRecord({'msg': 'second'}))
            finally:
                handler.close()
            self.assertIn('first', (Path(temporary) / (supervisor.LOG_NAME + '.1')).read_text())
            self.assertIn('second', path.read_text())

    def test_concurrent_request_events_remain_complete(self):
        logger = Mock()
        with tempfile.TemporaryDirectory() as temporary:
            stream = supervisor.SafeEventStream(logger, Path(temporary), 30)
            with redirect_stdout(stream), ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda _: supervisor.server.audit_request('/validate', 200, 0.1), range(50)))
        self.assertEqual(logger.info.call_count, 50)
        self.assertTrue(all(json.loads(call.args[0])['httpStatus'] == 200 for call in logger.info.call_args_list))
