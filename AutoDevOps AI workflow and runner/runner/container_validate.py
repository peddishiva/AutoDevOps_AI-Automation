"""Fixed entrypoint: no AI-supplied commands, credentials, or host mounts."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path('/work/repo')
ENV = {'PATH': os.environ['PATH'], 'HOME': '/tmp', 'CI': 'true',
       'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
       'GIT_TERMINAL_PROMPT': '0', 'PYTHONDONTWRITEBYTECODE': '1'}
ENV['AUTODEVOPS_REQUIRED_TEST_FILE'] = os.environ.get('AUTODEVOPS_REQUIRED_TEST_FILE', '')


def git_headers(text):
    # Plain unified multi-file diffs need explicit boundaries for --recount.
    # Paths have already passed the independent host policy; never rewrite them.
    lines = text.splitlines(keepends=True)
    result, has_header = [], False
    for index, line in enumerate(lines):
        if line.startswith('diff --git '):
            has_header = True
        if line.startswith('--- ') and index + 1 < len(lines) and lines[index + 1].startswith('+++ '):
            old = line[4:].strip().split('\t')[0]
            new = lines[index + 1][4:].strip().split('\t')[0]
            if not has_header:
                path = new[2:] if new != '/dev/null' else old[2:]
                result.append('diff --git a/' + path + ' b/' + path + '\n')
            has_header = False
        result.append(line)
    return ''.join(result).rstrip('\n') + '\n'


def run(command, timeout=120):
    # Output stays in bounded container tmpfs; don't accumulate arbitrary logs in RAM.
    with open('/tmp/check.log', 'w+') as output:
        try:
            completed = subprocess.run(command, cwd=ROOT, env=ENV, stdout=output,
                                       stderr=subprocess.STDOUT, timeout=timeout)
            code = completed.returncode
        except subprocess.TimeoutExpired:
            code = 124
        output.seek(0)
        log = output.read(60000)
        return code, log


def main():
    result = {'patchApplied': False, 'testsPassed': False, 'checksRun': 0}
    try:
        deadline = time.monotonic() + 30
        while not Path('/work/.ready').is_file():
            if time.monotonic() > deadline:
                raise RuntimeError('Timed out waiting for staged input')
            time.sleep(0.1)
        proposal = Path('/work/proposal.patch')
        Path('/work/apply.patch').write_text(git_headers(proposal.read_text()))
        # Read the changed paths from Git's interpretation of the complete patch.
        code, stats = run(['git', 'apply', '--recount', '--numstat', '/work/apply.patch'], 30)
        if code:
            result['testResults'] = {'stage': 'apply', 'exitCode': code,
                                     'message': 'Patch could not be read as a complete unified diff.'}
            return
        changed_files = []
        for line in stats.splitlines():
            fields = line.split('\t')
            if len(fields) != 3 or not fields[0].isdigit() or not fields[1].isdigit() or not fields[2]:
                raise RuntimeError('Unexpected patch statistics')
            changed_files.append(fields[2])
        if not changed_files:
            raise RuntimeError('Patch contains no changed files')
        for args in [['git', 'init', '-q'],
                     ['git', '-c', 'core.hooksPath=/dev/null', 'apply', '--recount', '--check', '/work/apply.patch'],
                     ['git', '-c', 'core.hooksPath=/dev/null', 'apply', '--recount', '/work/apply.patch']]:
            code, log = run(args, 30)
            if code:
                result['testResults'] = {'stage': 'apply', 'exitCode': code,
                                         'message': 'Patch did not apply to the clean base snapshot.'}
                return
        result['patchApplied'] = True
        result['changedFiles'] = sorted(set(changed_files))
        if ENV['AUTODEVOPS_REQUIRED_TEST_FILE']:
            command = ['node', '--test', '--test-reporter=/opt/autodevops/node_reporter.cjs']
            kind = 'node-test'
        elif list(ROOT.rglob('test_*.py')) or list(ROOT.rglob('*_test.py')):
            command = ['python3', '-m', 'unittest', 'discover', '-v']
            kind = 'python-unittest'
        elif any(list(ROOT.rglob(pattern)) for pattern in ('*.test.js', '*.test.mjs', '*.test.cjs', '*.spec.js', '*.spec.mjs', '*.spec.cjs')):
            command = ['node', '--test', '--test-reporter=/opt/autodevops/node_reporter.cjs']
            kind = 'node-test'
        else:
            result['testResults'] = {'stage': 'discovery', 'message': 'No supported built-in tests found. Configure a reviewed test image/entrypoint for other projects.'}
            return
        code, log = run(command)
        stats = json.loads(log) if kind == 'node-test' else {}
        match = re.search(r'Ran (\d+) tests?', log) if kind == 'python-unittest' else None
        count = stats.get('testsDiscovered', 0) if kind == 'node-test' else (int(match.group(1)) if match else 0)
        required_passed = stats.get('requiredTestPassed') if kind == 'node-test' else None
        result.update(checksRun=count, testsPassed=code == 0 and count > 0 and (not ENV['AUTODEVOPS_REQUIRED_TEST_FILE'] or required_passed is True),
                      testResults={'kind': kind, 'command': command, 'exitCode': code,
                                   'testsDiscovered': count,
                                   'passed': stats.get('passed') if kind == 'node-test' else (count if code == 0 else None),
                                   'failed': stats.get('failed') if kind == 'node-test' else None,
                                   'skipped': stats.get('skipped') if kind == 'node-test' else None,
                                   'pending': stats.get('pending') if kind == 'node-test' else None,
                                   'fileFailures': stats.get('fileFailures') if kind == 'node-test' else None,
                                   'requiredTestPassed': required_passed,
                                   'message': 'Raw test output is withheld to prevent disclosure of sensitive data.'})
    except Exception:
        result['testResults'] = {'stage': 'runner', 'message': 'Sandbox runner error; inspect the local service configuration.'}
    finally:
        print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
