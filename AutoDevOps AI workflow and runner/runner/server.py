"""Local AutoDevOps runner. Standard library only; requires Docker Desktop."""
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
STATE = HERE / '.state'
# Pin the reviewed image so a mutable tag cannot change the sandbox runtime.
IMAGE = 'sha256:2b031c81bd0df7e3fea72d5e024c897ed0f69ab394bf2dbeccc0e0ecf94ae8b2'
LIMIT = 20 * 1024 * 1024
LOCK = threading.Lock()
CAPACITY = threading.BoundedSemaphore(2)
POLICY_FILE = HERE / 'repositories.json'
PROTECTED = re.compile(r'(^|/)(\.git|\.github|\.gitlab|\.circleci|\.aws|\.ssh|\.codex|\.agents|\.cursor|secrets?|credentials?|deploy(?:ment)?|infra|terraform)(/|$)|(^|/)(\.env(?:\..*)?|\.npmrc|\.pypirc|\.gitmodules|\.gitattributes|AGENTS\.md|CLAUDE\.md|Jenkinsfile|Dockerfile(?:\..*)?|docker-compose[^/]*|.*\.(pem|key|p12|pfx|tf))$', re.I)


def repo_key(owner, name):
    return f'{str(owner).lower()}/{str(name).lower()}'


def load_repository_policies():
    """Load explicit per-repository scope; malformed config fails closed."""
    try:
        raw = json.loads(POLICY_FILE.read_text(encoding='utf-8'))
        entries = raw['repositories']
        if not isinstance(entries, dict) or not entries:
            raise ValueError('repositories must be a non-empty object')
        policies = {}
        for repository, policy in entries.items():
            if not isinstance(repository, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}', repository):
                raise ValueError('invalid repository key')
            if not isinstance(policy, dict):
                raise ValueError('repository policy must be an object')
            allowed = policy.get('allowedFiles')
            test_dir = policy.get('newTestDirectory')
            suffix = policy.get('newTestSuffix')
            required = policy.get('requiredTestFile', '')
            if (not isinstance(allowed, list) or not all(isinstance(x, str) and safe_path(x) and not PROTECTED.search(x) for x in allowed)
                    or len(set(allowed)) != len(allowed)):
                raise ValueError('allowedFiles must contain unique safe relative paths')
            if not isinstance(test_dir, str) or not safe_path(test_dir) or not isinstance(suffix, str) or not re.fullmatch(r'(?:\.[A-Za-z0-9]{1,10}){1,3}', suffix):
                raise ValueError('invalid new test policy')
            if not isinstance(required, str) or (required and (not safe_path(required) or PROTECTED.search(required))):
                raise ValueError('requiredTestFile must be empty or a safe relative path')
            if required and (PurePosixPath(required).parent.as_posix() != test_dir or not PurePosixPath(required).name.endswith(suffix)):
                raise ValueError('requiredTestFile must be in newTestDirectory')
            policies[repo_key(*repository.split('/', 1))] = {
                'allowedFiles': frozenset(allowed), 'newTestDirectory': test_dir,
                'newTestSuffix': suffix, 'requiredTestFile': required,
            }
        return policies
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError('Invalid runner/repositories.json; repository access is disabled') from exc


def repository_policy(owner, name):
    return REPOSITORY_POLICIES.get(repo_key(owner, name))


class Problem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@contextmanager
def db():
    connection = sqlite3.connect(STATE / 'requests.sqlite', timeout=10)
    try:
        connection.execute('PRAGMA journal_mode=WAL')
        with connection:
            yield connection
    finally:
        connection.close()


def initialize():
    STATE.mkdir(exist_ok=True)
    token = STATE / 'runner-token'
    if not token.exists():
        token.write_text(secrets.token_hex(32))
        token.chmod(0o600)
    with db() as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS contexts (key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, data TEXT NOT NULL)')
        connection.execute('CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY, data TEXT NOT NULL)')
    return token.read_text().strip()


def mark_interrupted_attempts():
    """After exclusive listener acquisition, fail closed on unfinished attempts.

    Never replay automatically: a previous process may have stopped after
    executing a patch. Preserve attempt records and the three-attempt limit.
    """
    changed = 0
    with db() as connection:
        rows = connection.execute("SELECT key,data FROM attempts WHERE json_extract(data,'$.status')='running'").fetchall()
        for key, raw in rows:
            value = json.loads(raw)
            value['status'] = 'interrupted'
            connection.execute('UPDATE attempts SET data=? WHERE key=?', (json.dumps(value), key))
            changed += 1
    return changed


def check_issue(p):
    if not isinstance(p, dict):
        raise Problem(400, 'Expected object')
    owner = p.get('repoOwner')
    name = p.get('repoName')
    request_id = p.get('requestId')
    if not isinstance(owner, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', owner) or owner in ('.', '..'):
        raise Problem(400, 'Invalid repository owner')
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name) or name in ('.', '..'):
        raise Problem(400, 'Invalid repository name')
    if repository_policy(owner, name) is None:
        raise Problem(403, 'Repository is not allowed')
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}', request_id):
        raise Problem(400, 'Invalid requestId')
    branch = p.get('baseBranch', 'main')
    if not isinstance(branch, str):
        raise Problem(400, 'Invalid branch')
    if len(branch) > 255 or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./-]*', branch) or '..' in branch or '//' in branch or branch.endswith(('/', '.', '.lock')):
        raise Problem(400, 'Invalid branch')
    return digest([p['repoOwner'].lower(), p['repoName'].lower(), p['requestId']])


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.hostname not in ('api.github.com', 'codeload.github.com', 'github.com'):
            raise Problem(502, 'Unexpected repository download redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'Local-AutoDevOps-Runner', 'Accept': 'application/vnd.github+json'})
    with urllib.request.build_opener(SafeRedirect()).open(request, timeout=30) as response:
        result = response.read(LIMIT + 1)
    if len(result) > LIMIT:
        raise Problem(413, 'Repository download exceeds 20 MiB limit')
    return result


def safe_path(path):
    p = PurePosixPath(path)
    return bool(path) and not p.is_absolute() and not any(x in ('', '.', '..') for x in path.split('/')) and not re.search(r'[\\:\x00-\x1f"]', path)


REPOSITORY_POLICIES = load_repository_policies()


def unpack_source(archive, destination):
    total, count = 0, 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as bundle:
        for member in bundle:
            if not member.isfile():
                continue  # Never extract symlinks, devices, hard links, or metadata.
            relative = member.name.partition('/')[2]
            if not safe_path(relative):
                raise Problem(400, 'Unsafe archive path')
            if any(part in ('.git', 'node_modules', '.venv', 'venv', '__pycache__') for part in PurePosixPath(relative).parts):
                continue
            # Protected files must not reach the snapshot or test container.
            if PROTECTED.search(relative):
                continue
            total += member.size
            count += 1
            if total > LIMIT or member.size > 2 * 1024 * 1024 or count > 5000:
                raise Problem(413, 'Repository expands beyond runner limits')
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.extractfile(member).read())


def context(p):
    key = check_issue(p)
    fingerprint = digest({k: p.get(k) for k in ('repoOwner', 'repoName', 'baseBranch', 'issueNumber', 'title', 'body')})
    with LOCK:
        with db() as connection:
            cached = connection.execute('SELECT fingerprint,data FROM contexts WHERE key=?', (key,)).fetchone()
        if cached:
            if cached[0] != fingerprint:
                raise Problem(409, 'requestId already belongs to different issue data; use a new event requestId')
            saved = json.loads(cached[1])
            if saved.get('workflowExecutionId') != str(p.get('executionId', p['requestId'])):
                raise Problem(409, 'Duplicate requestId from a different workflow execution; review the original execution, or deliberately send a new requestId')
            return saved
        branch = urllib.parse.quote(str(p.get('baseBranch', 'main')), safe='')
        policy = repository_policy(p['repoOwner'], p['repoName'])
        base = f'https://api.github.com/repos/{urllib.parse.quote(p["repoOwner"], safe="")}/{urllib.parse.quote(p["repoName"], safe="")}'
        commit = json.loads(download(base + '/commits/' + branch))['sha']
        if not re.fullmatch(r'[a-f0-9]{40}', commit):
            raise Problem(502, 'Invalid GitHub commit')
        snapshot = STATE / key
        if snapshot.exists():
            shutil.rmtree(snapshot)  # key is a SHA-256 digest inside this private state directory.
        snapshot.mkdir()
        try:
            unpack_source(download(base + '/tarball/' + commit), snapshot)
            required_test = policy['requiredTestFile']
            if required_test and not (snapshot / required_test).is_file():
                raise Problem(422, 'The configured protected test file is missing')
            files, size = [], 0
            for file in sorted(snapshot.rglob('*')):
                if not file.is_file():
                    continue
                path = file.relative_to(snapshot).as_posix()
                if PROTECTED.search(path) or file.suffix.lower() not in ('.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.json', '.md', '.toml', '.txt', '.yaml', '.yml'):
                    continue
                content = file.read_bytes()
                if len(content) > 20000 or b'\0' in content or size + len(content) > 100000:
                    continue
                files.append({'path': path, 'content': content.decode('utf-8', errors='replace')})
                size += len(content)
                if len(files) >= 30:
                    break
            result = {**{k: p.get(k) for k in ('repoOwner', 'repoName', 'baseBranch', 'issueNumber', 'title', 'body', 'requestId')},
                      'baseCommit': commit, 'snapshotId': key, 'files': files,
                      'workflowExecutionId': str(p.get('executionId', p['requestId'])),
                      'contextMayBePartial': True, 'runnerPolicy': 'Only explicitly approved public repositories; no external dependency installation; Python unittest or Node node:test; no AI-supplied commands.'}
            with db() as connection:
                connection.execute('INSERT INTO contexts VALUES (?,?,?)', (key, fingerprint, json.dumps(result)))
            return result
        except Exception:
            shutil.rmtree(snapshot, ignore_errors=True)
            raise


def check_patch(patch):
    if not isinstance(patch, str) or not patch or len(patch.encode()) > 200000:
        raise Problem(400, 'Missing or oversized patch')
    if not patch.startswith(('diff --git ', '--- ')) or not re.search(r'^@@ ', patch, re.M):
        raise Problem(400, 'Expected git unified diff with hunks')
    if re.search(r'^(?:rename |copy |GIT binary patch|Binary files |(?:new|old|deleted file) mode (?:120000|160000))', patch, re.M):
        raise Problem(400, 'Renames, binary files, links, and submodules are not supported')
    paths = []
    for line in patch.splitlines():
        if line.startswith('diff --git '):
            match = re.fullmatch(r'diff --git a/([^\s"]+) b/([^\s"]+)', line)
            if not match or match[1] != match[2]:
                raise Problem(400, 'Unsafe diff header')
            paths.append(match[1])
        elif line.startswith(('--- ', '+++ ')):
            path = line[4:].split('\t')[0]
            if path == '/dev/null':
                continue
            if not path.startswith(('a/', 'b/')):
                raise Problem(400, 'Expected a/ or b/ file prefix')
            paths.append(path[2:])
        elif re.match(r'^(?:new file mode|old mode|new mode|deleted file mode) ', line) and not re.fullmatch(r'(?:new file mode|old mode|new mode|deleted file mode) 100(?:644|755)', line):
            raise Problem(400, 'Only regular files are supported')
    if not paths or len(set(paths)) > 20:
        raise Problem(400, 'Invalid patch file count')
    for path in paths:
        if not safe_path(path) or PROTECTED.search(path):
            raise Problem(403, 'Protected or unsafe patch path')
    return paths


def is_test_file(path, policy=None):
    parts = PurePosixPath(path).parts
    name = parts[-1].lower()
    configured_test = bool(policy and PurePosixPath(path).parent.as_posix() == policy['newTestDirectory']
                           and name.endswith(policy['newTestSuffix'].lower()))
    return (configured_test or any(part.lower() in ('test', 'tests', '__tests__') for part in parts[:-1])
            or name.startswith('test_') or name.endswith('_test.py')
            or any(name.endswith(suffix) for suffix in ('.test.js', '.test.mjs', '.test.cjs', '.spec.js', '.spec.mjs', '.spec.cjs', '.test.ts', '.spec.ts')))


def permitted_patch_path(repository, path):
    if '/' not in repository:
        return False
    owner, name = repository.split('/', 1)
    policy = repository_policy(owner, name)
    if not policy or not safe_path(path) or PROTECTED.search(path):
        return False
    if path in policy['allowedFiles']:
        return True
    test_dir = re.escape(policy['newTestDirectory'])
    suffix = re.escape(policy['newTestSuffix'])
    return re.fullmatch(test_dir + r'/[A-Za-z0-9_-]+' + suffix, path) is not None


def safe_test_results(data):
    """Never return untrusted output, including results cached before redaction."""
    if not isinstance(data, dict):
        return {'message': 'Validation evidence is unavailable.'}
    result = {}
    stage = data.get('stage')
    if stage in ('apply', 'discovery', 'runner', 'infrastructure'):
        result['stage'] = stage
    kind = data.get('kind')
    if kind in ('python-unittest', 'node-test'):
        result['kind'] = kind
        result['command'] = (['node', '--test', '--test-reporter=/opt/autodevops/node_reporter.cjs'] if kind == 'node-test'
                             else ['python3', '-m', 'unittest', 'discover', '-v'])
    if isinstance(data.get('requiredTestPassed'), bool):
        result['requiredTestPassed'] = data['requiredTestPassed']
    for key in ('exitCode', 'testsDiscovered', 'passed', 'failed', 'skipped', 'pending', 'fileFailures'):
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and -1 <= value <= 1000000:
            result[key] = value
    result['message'] = ('Patch could not be applied to the base snapshot.' if stage == 'apply'
                         else 'No supported tests were found.' if stage == 'discovery'
                         else 'Sandbox infrastructure or runner error.' if stage in ('runner', 'infrastructure')
                         else 'Raw test output and names are withheld to prevent sensitive-data disclosure.')
    return result


def docker(*args, timeout=30, data=None):
    completed = subprocess.run(['docker', *args], input=data, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=timeout,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if completed.returncode:
        raise RuntimeError(completed.stderr.decode(errors='replace')[:2000])
    return completed.stdout


def container_archive(snapshot, patch):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as bundle:
        root = tarfile.TarInfo('repo')
        root.uid = root.gid = 1000
        root.mode, root.type = 0o755, tarfile.DIRTYPE
        bundle.addfile(root)
        for file in sorted(snapshot.rglob('*')):
            source_path = file.relative_to(snapshot).as_posix()
            # Older cached snapshots may predate the protected-file filter.
            if PROTECTED.search(source_path):
                continue
            relative = 'repo/' + source_path
            info = tarfile.TarInfo(relative)
            info.uid = info.gid = 1000
            info.mode = 0o755 if file.is_dir() else 0o644
            if file.is_dir():
                info.type = tarfile.DIRTYPE
                bundle.addfile(info)
            else:
                raw = file.read_bytes()
                info.size = len(raw)
                bundle.addfile(info, io.BytesIO(raw))
        info = tarfile.TarInfo('proposal.patch')
        raw = patch.encode()
        info.uid = info.gid = 1000
        info.mode, info.size = 0o644, len(raw)
        bundle.addfile(info, io.BytesIO(raw))
        ready = tarfile.TarInfo('.ready')
        ready.uid = ready.gid = 1000
        ready.mode = 0o644
        bundle.addfile(ready)
    return stream.getvalue()


def validate(p):
    key = check_issue(p)
    policy = repository_policy(p['repoOwner'], p['repoName'])
    paths = check_patch(p.get('patch'))
    if any(not permitted_patch_path(repo_key(p['repoOwner'], p['repoName']), path) for path in paths):
        raise Problem(403, 'Patch file is not explicitly approved')
    with db() as connection:
        row = connection.execute('SELECT data FROM contexts WHERE key=?', (key,)).fetchone()
    if not row:
        raise Problem(409, 'Retrieve repository context first')
    saved = json.loads(row[0])
    if p.get('baseBranch', 'main') != saved.get('baseBranch', 'main') or p.get('issueNumber') != saved.get('issueNumber'):
        raise Problem(409, 'Validation metadata does not match saved context')
    snapshot = STATE / key
    required_test = policy['requiredTestFile']
    if required_test and not (snapshot / required_test).is_file():
        raise Problem(422, 'The configured protected test file is missing')
    if any(is_test_file(path, policy) and (snapshot / path).is_file() for path in paths):
        raise Problem(403, 'Existing test files are protected; add a new test file instead')
    # Same request and same patch always return the same result; retries use replacement patches.
    attempt_key = digest([key, p['patch']])
    with LOCK:
        with db() as connection:
            cached = connection.execute('SELECT data FROM attempts WHERE key=?', (attempt_key,)).fetchone()
            if cached:
                value = json.loads(cached[0])
                if value.get('status') in ('running', 'interrupted'):
                    raise Problem(409, 'Attempt is already running or was interrupted; use a new requestId after investigation')
                value['testResults'] = safe_test_results(value.get('testResults'))
                return {**value, 'cached': True}
            count = connection.execute('SELECT COUNT(*) FROM attempts WHERE json_extract(data,\'$.snapshotId\')=?', (key,)).fetchone()[0]
            if count >= 3:
                raise Problem(409, 'Maximum three distinct patch attempts reached')
            connection.execute('INSERT INTO attempts VALUES (?,?)', (attempt_key, json.dumps({'status': 'running', 'snapshotId': key})))
    container_id = None
    result = {'patchApplied': False, 'testsPassed': False, 'baseCommit': saved['baseCommit'], 'snapshotId': key,
              'repoOwner': p['repoOwner'], 'repoName': p['repoName'], 'attempt': count + 1}
    try:
        container_id = docker('create', '--network=none', '--read-only', '--cap-drop=ALL',
                              '--security-opt=no-new-privileges', '--memory=512m', '--memory-swap=512m',
                              '--cpus=1', '--pids-limit=128', '--ulimit', 'fsize=1048576:1048576',
                              '--log-opt', 'max-size=1m', '--log-opt', 'max-file=1',
                              '--tmpfs', '/work:rw,noexec,nosuid,size=96m,mode=1777',
                              '--tmpfs', '/tmp:rw,noexec,nosuid,size=16m,mode=1777',
                              '--user=1000:1000', '--env', 'AUTODEVOPS_REQUIRED_TEST_FILE=' + required_test, IMAGE).decode().strip()
        if not re.fullmatch(r'[a-f0-9]{64}', container_id):
            raise RuntimeError('Invalid Docker container ID')
        docker('start', container_id)
        docker('exec', '-i', '--user=1000:1000', container_id, 'python3', '/opt/autodevops/stage.py',
               data=container_archive(STATE / key, p['patch']))
        exit_code = docker('wait', container_id, timeout=240).decode().strip()
        if exit_code != '0':
            raise RuntimeError('Sandbox entrypoint exited with status ' + exit_code)
        raw = docker('logs', container_id)
        if len(raw) > 100000:
            raise RuntimeError('Sandbox result exceeds limit')
        evidence = json.loads(raw)
        result.update(evidence)
        changed = evidence.get('changedFiles')
        if evidence.get('patchApplied') is True and (not isinstance(changed, list)
                or not all(isinstance(path, str) for path in changed)
                or sorted(set(changed)) != sorted(set(paths))):
            raise RuntimeError('Changed-file evidence does not match the approved patch')
        result['testsPassed'] = evidence.get('patchApplied') is True and evidence.get('testsPassed') is True and isinstance(evidence.get('checksRun'), int) and evidence['checksRun'] > 0
        result.update(baseCommit=saved['baseCommit'], snapshotId=key, attempt=count + 1)
    except Exception as exc:
        result['testsPassed'] = False
        result['testResults'] = {'stage': 'infrastructure', 'errorType': type(exc).__name__,
                                 'message': 'Sandbox infrastructure error; inspect the local service configuration.'}
    finally:
        if container_id and re.fullmatch(r'[a-f0-9]{64}', container_id):
            try:
                docker('rm', '-f', container_id)
            except Exception:
                pass
    result['status'] = 'complete'
    result['testResults'] = safe_test_results(result.get('testResults'))
    with db() as connection:
        connection.execute('UPDATE attempts SET data=? WHERE key=?', (json.dumps(result), attempt_key))
    return result


def audit_request(path, status, elapsed):
    """Log only fixed, non-sensitive metadata; never serialize request data."""
    operation = {'/context': 'context', '/validate': 'validate'}.get(path, 'unknown')
    safe_status = status if type(status) is int and 100 <= status <= 599 else 500
    event = {'event': 'runner_request', 'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
             'operation': operation, 'httpStatus': safe_status,
             'durationMs': max(0, min(int(elapsed * 1000), 86400000))}
    try:
        # One write per event prevents concurrent request threads from
        # interleaving JSON fragments in the supervised audit stream.
        sys.stdout.write(json.dumps(event, separators=(',', ':')) + '\n')
        sys.stdout.flush()
    except OSError:
        pass  # An unavailable log sink must not expose request contents.


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, status, value):
        self._audit_status = status
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/health':
            self.respond(200, {'service': 'autodevops-runner', 'status': 'ready'})
        elif self.path == '/ready':
            # Distinguish a live host process from a usable Docker sandbox.
            # Docker details and error text must never enter the response.
            try:
                docker('image', 'inspect', IMAGE, timeout=5)
                self.respond(200, {'service': 'autodevops-runner', 'status': 'ready'})
            except Exception:
                self.respond(503, {'service': 'autodevops-runner', 'status': 'not_ready'})
        else:
            self.respond(404, {'service': 'autodevops-runner', 'status': 'not_found'})

    def do_POST(self):
        started = time.monotonic()
        self._audit_status = 500
        try:
            self.handle_post()
        finally:
            audit_request(self.path, self._audit_status, time.monotonic() - started)

    def handle_post(self):
        if not hmac.compare_digest(self.headers.get('X-Runner-Token', ''), self.server.token):
            self.respond(401, {'error': 'Unauthorized'})
            return
        if not CAPACITY.acquire(blocking=False):
            self.respond(429, {'error': 'Runner busy; retry later'})
            return
        try:
            self.connection.settimeout(15)
            length = int(self.headers.get('Content-Length', '0'))
            if length < 2 or length > 1000000:
                raise Problem(413, 'Invalid body size')
            payload = json.loads(self.rfile.read(length))
            if self.path == '/context':
                result = context(payload)
            elif self.path == '/validate':
                result = validate(payload)
                if (not isinstance(result, dict) or result.get('status') != 'complete'
                        or type(result.get('patchApplied')) is not bool
                        or type(result.get('testsPassed')) is not bool
                        or not isinstance(result.get('testResults'), dict)
                        or (result['testsPassed'] and (not result['patchApplied']
                            or type(result.get('checksRun')) is not int or result['checksRun'] < 1))):
                    self.respond(502, {'error': 'Invalid sandbox validation response'})
                    return
                # Infrastructure failures must not be presented as failed tests:
                # n8n routes non-2xx responses to its safe error branch.
                if result.get('testResults', {}).get('stage') in ('infrastructure', 'runner'):
                    self.respond(502, result)
                    return
            else:
                raise Problem(404, 'Unknown endpoint')
            self.respond(200, result)
        except Problem as exc:
            self.respond(exc.status, {'error': exc.message})
        except Exception as exc:
            self.respond(502, {'error': type(exc).__name__, 'message': 'Runner request failed; inspect the local service configuration.'})
        finally:
            CAPACITY.release()


class ExclusiveHTTPServer(ThreadingHTTPServer):
    # SO_REUSEADDR on Windows can permit multiple listeners on the same port.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == '__main__':
    # Bind before recovering state: an existing live instance must prevent a
    # second instance from marking its active requests as interrupted.
    server = ExclusiveHTTPServer(('127.0.0.1', 8787), Handler)
    try:
        server.token = initialize()
        interrupted = mark_interrupted_attempts()
    except Exception:
        server.server_close()
        raise
    print(json.dumps({'event': 'service_started', 'service': 'autodevops-runner', 'bind': '127.0.0.1:8787'}), flush=True)
    if interrupted:
        print(json.dumps({'event': 'attempts_interrupted', 'count': interrupted}), flush=True)
    server.serve_forever()

