FROM docker.n8n.io/n8nio/n8n:2.46.6

USER root
COPY patch-webhook.js /tmp/patch-webhook.js
COPY verify-webhook.js /tmp/verify-webhook.js
RUN node /tmp/patch-webhook.js && node /tmp/verify-webhook.js && rm /tmp/patch-webhook.js /tmp/verify-webhook.js
USER node
