"""Supervise the local runner and retain only allowlisted audit events.

Run under a user-account startup mechanism only after reviewing deployment.
The runner stays on loopback and an exclusive port prevents duplicate service.
"""
import argparse
from contextlib import redirect_stdout
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import threading
import time
from pathlib import Path

import server

HERE = Path(__file__).resolve().parent
STATE = HERE / '.state'
LOG_NAME = 'supervisor-audit.log'
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 30


class DailySizeRotatingHandler(RotatingFileHandler):
    """Rotate on a UTC date change or size cap, whichever comes first."""

    def __init__(self, filename):
        super().__init__(filename, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding='utf-8')
        timestamp = Path(filename).stat().st_mtime
        self.current_day = time.strftime('%Y-%m-%d', time.gmtime(timestamp))

    def shouldRollover(self, record):
        day = time.strftime('%Y-%m-%d', time.gmtime())
        if day != self.current_day:
            self.current_day = day
            return True
        return super().shouldRollover(record)


def safe_event(line):
    """Accept only fixed runner metadata; do not persist arbitrary output."""
    if len(line) > 4096:
        return None
    try:
        event = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(event, dict):
        return None
    kind = event.get('event')
    if kind == 'runner_request':
        allowed = {'event', 'time', 'operation', 'httpStatus', 'durationMs'}
        if (set(event) != allowed or event.get('operation') not in ('context', 'validate', 'unknown')
                or not isinstance(event.get('time'), str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', event['time'])
                or type(event.get('httpStatus')) is not int or not 100 <= event['httpStatus'] <= 599
                or type(event.get('durationMs')) is not int or not 0 <= event['durationMs'] <= 86400000):
            return None
    elif kind == 'service_started':
        if event != {'event': 'service_started', 'service': 'autodevops-runner', 'bind': '127.0.0.1:8787'}:
            return None
    elif kind == 'attempts_interrupted':
        if set(event) != {'event', 'count'} or type(event['count']) is not int or not 1 <= event['count'] <= 1000000:
            return None
    else:
        return None
    return event


def prune_logs(directory, days, now=None):
    """Prune only this supervisor's numbered log files, never old user logs."""
    cutoff = (time.time() if now is None else now) - days * 86400
    for number in range(1, BACKUPS + 1):
        path = directory / (LOG_NAME + '.' + str(number))
        if path.is_file() and not path.is_symlink() and path.stat().st_mtime < cutoff:
            path.unlink()


class SafeEventStream(io.TextIOBase):
    def __init__(self, logger, directory, days):
        self.logger, self.directory, self.days = logger, directory, days
        self.pending = ''
        self.lock = threading.RLock()
        self.next_prune = time.monotonic() + 3600

    def write(self, text):
        with self.lock:
            self.pending += text
            while '\n' in self.pending:
                line, self.pending = self.pending.split('\n', 1)
                event = safe_event(line)
                if event is not None:
                    self.logger.info(json.dumps(event, separators=(',', ':')))
                if time.monotonic() >= self.next_prune:
                    prune_logs(self.directory, self.days)
                    self.next_prune = time.monotonic() + 3600
            if len(self.pending) > 4096:
                self.pending = ''
        return len(text)

    def flush(self):
        pass


def run(days):
    STATE.mkdir(exist_ok=True)
    handler = DailySizeRotatingHandler(STATE / LOG_NAME)
    logger = logging.getLogger('autodevops-supervisor')
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    logger.propagate = False
    httpd = None
    try:
        prune_logs(STATE, days)
        # The scheduler supervises this same process, avoiding orphan children.
        # Bind exclusively before touching records from a previous process.
        httpd = server.ExclusiveHTTPServer(('127.0.0.1', 8787), server.Handler)
        httpd.token = server.initialize()
        interrupted = server.mark_interrupted_attempts()
        (STATE / 'service.pid').write_text(str(os.getpid()), encoding='ascii')
        with redirect_stdout(SafeEventStream(logger, STATE, days)):
            print(json.dumps({'event': 'service_started', 'service': 'autodevops-runner', 'bind': '127.0.0.1:8787'}), flush=True)
            if interrupted:
                print(json.dumps({'event': 'attempts_interrupted', 'count': interrupted}), flush=True)
            httpd.serve_forever()
        raise RuntimeError('Runner stopped unexpectedly')
    except Exception:
        logger.info(json.dumps({'event': 'service_failed', 'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}))
        raise
    finally:
        if httpd:
            httpd.server_close()
        logger.removeHandler(handler)
        handler.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--retention-days', type=int, choices=(7, 30, 90), required=True)
    run(parser.parse_args().retention_days)
