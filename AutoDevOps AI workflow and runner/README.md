# AutoDevOps AI project files

This folder contains the n8n workflow template, detailed setup guide, runner source and version-specific n8n webhook security patch.

Start with `AUTODEVOPS_SETUP_GUIDE.md` or `AutoDevOps_Workflow_and_Setup_Guide.pdf`. The guide explains how to install and configure the included components and how to design the runner and security image from scratch.

The workflow JSON alone is not a complete installation. The `runner/` and `n8n-security/` source folders, Docker images and fresh webhook, OpenRouter and runner credentials are required. The runner accepts any public GitHub repository that an operator explicitly adds to `runner/repositories.json`. Each entry limits editable source files and new tests. Private repositories need a separate authentication design; projects requiring dependencies or other languages need a reviewed test image and command.

The runner controls Docker on its host, so protect that host. The n8n patch is version-specific and requires review for each upgrade. Repository context sent to OpenRouter may be partial; review every proposed patch.

No n8n database, credential store, generated runner token, backup archive, or provider tunnel configuration is included.

