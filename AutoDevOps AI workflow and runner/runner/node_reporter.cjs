// Trusted parent-side reporter: never emit arbitrary test output or names.
const path = require('node:path');

module.exports = async function* (source) {
  const configured = process.env.AUTODEVOPS_REQUIRED_TEST_FILE;
  const required = configured ? path.resolve(process.cwd(), configured) : null;
  let testsDiscovered = 0, passed = 0, failed = 0, skipped = 0, pending = 0, fileFailures = 0, requiredPassed = 0;
  for await (const event of source) {
    if (event.type !== 'test:pass' && event.type !== 'test:fail') continue;
    const data = event.data || {};
    // Node also emits a file-level pass when a process exits before running a named test.
    if (!data.file || typeof data.name !== 'string' || data.details?.type !== 'test') continue;
    if (path.resolve(data.name) === path.resolve(data.file)) {
      if (event.type === 'test:fail' && !data.skip && !data.todo) fileFailures++;
      continue;
    }
    if (data.skip) { skipped++; continue; }
    if (data.todo) { pending++; continue; }
    testsDiscovered++;
    if (event.type === 'test:pass') {
      passed++;
      if (required && path.resolve(data.file) === required) requiredPassed++;
    } else {
      failed++;
    }
  }
  yield JSON.stringify({ testsDiscovered, passed, failed, skipped, pending, fileFailures, requiredTestPassed: required ? requiredPassed > 0 : null });
};
