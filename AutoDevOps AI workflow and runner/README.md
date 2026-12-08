# AutoDevOps AI project files

This folder contains the n8n workflow template, setup guide, runner source, and local n8n webhook security patch.

Start with `AUTODEVOPS_SETUP_GUIDE.md` or `AutoDevOps_Workflow_and_Setup_Guide.pdf`. Import `sanitized version.json` into a new n8n instance, then create fresh webhook, OpenRouter, and runner credentials there. The workflow JSON contains no credential references or secret values.

The runner and security image are required for the workflow to run. Docker Desktop, Python, a configured n8n instance, a reviewed sandbox image, and client-owned credentials must be set up as the guide describes. The supplied policy targets the public demo repository; another repository needs reviewed allowlist and test changes before use.

No n8n database, credential store, generated runner token, backup archive, or provider tunnel configuration is included.
