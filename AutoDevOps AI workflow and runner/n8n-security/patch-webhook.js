// Version-specific defense for one webhook. Fail the build on source drift.
const fs = require('node:fs');
const crypto = require('node:crypto');
const path = require('node:path');

const base = '/usr/local/lib/node_modules/n8n/node_modules/.pnpm';
const matches = [...new Set(fs.readdirSync(base).map(name => path.join(base, name, 'node_modules/n8n-nodes-base/dist/nodes/Webhook/utils.js')).filter(file => fs.existsSync(file)).map(file => fs.realpathSync(file)))];
if (matches.length !== 1) throw new Error('Expected exactly one n8n webhook module');
const file = matches[0];
const source = fs.readFileSync(file, 'utf8');
const expected = '123bdde72f58b1712d75a8f177f5dea8fe4c5903032b2b983ace85060232f180';
if (crypto.createHash('sha256').update(source).digest('hex') !== expected) throw new Error('Unexpected n8n webhook module; review before updating');
const original = "        (0, n8n_workflow_1.recordConsumedAuth)(req, [headerName]);\n";
if (source.split(original).length !== 2) throw new Error('Expected exactly one header-auth handling site');
const revised = original + "        if (ctx.getNodeParameter('path', '') === 'autodevops-v2' && headerName === 'x-autodevops-key') {\n            delete req.headers[headerName];\n        }\n";
fs.writeFileSync(file, source.replace(original, revised));
