// Uses synthetic credentials only; exercises the installed n8n auth function.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const base = '/usr/local/lib/node_modules/n8n/node_modules/.pnpm';
const modulePath = fs.readdirSync(base).map(name => path.join(base, name, 'node_modules/n8n-nodes-base/dist/nodes/Webhook/utils.js')).find(file => fs.existsSync(file));
const { validateWebhookAuthentication } = require(modulePath);
const { Webhook } = require(path.join(path.dirname(modulePath), 'Webhook.node.js'));

function context(nodePath, supplied, headerName = 'X-AutoDevOps-Key') {
  const req = { headers: { [headerName.toLowerCase()]: supplied, 'content-type': 'application/json' } };
  return {
    req,
    getRequestObject: () => req,
    getHeaderData: () => req.headers,
    getNodeParameter: (key, fallback) => ({ authentication: 'headerAuth', path: nodePath })[key] ?? fallback,
    getCredentials: async () => ({ name: headerName, value: 'synthetic-test-secret' }),
  };
}

(async () => {
  const good = context('autodevops-v2', 'synthetic-test-secret');
  await validateWebhookAuthentication(good, 'authentication');
  assert.equal(good.req.headers['x-autodevops-key'], undefined);
  assert.equal(good.req.headers['content-type'], 'application/json');
  const bad = context('autodevops-v2', 'wrong');
  await assert.rejects(validateWebhookAuthentication(bad, 'authentication'), error => error.responseCode === 403);
  const otherPath = context('other-workflow', 'synthetic-test-secret');
  await validateWebhookAuthentication(otherPath, 'authentication');
  assert.equal(otherPath.req.headers['x-autodevops-key'], 'synthetic-test-secret');
  const otherHeader = context('autodevops-v2', 'synthetic-test-secret', 'X-Other-Key');
  await validateWebhookAuthentication(otherHeader, 'authentication');
  assert.equal(otherHeader.req.headers['x-other-key'], 'synthetic-test-secret');
  const nodeContext = context('autodevops-v2', 'synthetic-test-secret');
  nodeContext.req.method = 'POST';
  nodeContext.req.ips = [];
  nodeContext.req.body = { issueNumber: 42 };
  nodeContext.getNode = () => ({ name: 'synthetic webhook', typeVersion: 2, type: 'n8n-nodes-base.webhook', parameters: {} });
  nodeContext.getChildNodes = () => [{ name: 'synthetic response', type: 'n8n-nodes-base.respondToWebhook' }];
  nodeContext.getResponseObject = () => ({});
  const getParameter = nodeContext.getNodeParameter;
  nodeContext.getNodeParameter = (key, fallback) => key === 'httpMethod' ? 'POST' : key === 'responseMode' ? 'responseNode' : getParameter(key, fallback);
  nodeContext.getNodeWebhookUrl = () => 'http://localhost/webhook/autodevops-v2';
  nodeContext.getMode = () => 'manual';
  const result = await new Webhook().webhook(nodeContext);
  assert.equal(result.workflowData[0][0].json.headers['x-autodevops-key'], undefined);
  assert.equal(result.workflowData[0][0].json.body.issueNumber, 42);
  console.log('Synthetic webhook authentication and header-removal checks passed');
})().catch(error => { console.error(error.message); process.exitCode = 1; });
