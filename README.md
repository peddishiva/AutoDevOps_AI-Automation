# AutoDevOps AI

AutoDevOps AI accepts an issue request through an authenticated n8n webhook, retrieves an approved public GitHub repository snapshot, asks an AI model to propose a patch, and validates the patch in a restricted Docker container. It can request up to two repair proposals after failed validation and returns a patch plus a safe test summary for human review.

It does not commit, push, merge, or deploy changes. A passing test result is evidence from the configured checks, not proof that a fix is correct.

## Project files

- [`sanitized version.json`](AutoDevOps%20AI%20workflow%20and%20runner/sanitized%20version.json): n8n workflow template with credential references removed.
- [`AUTODEVOPS_SETUP_GUIDE.md`](AutoDevOps%20AI%20workflow%20and%20runner/AUTODEVOPS_SETUP_GUIDE.md): installation, credentials, Docker runner, isolated test space, and from-scratch design instructions.
- [`AutoDevOps_Workflow_and_Setup_Guide.pdf`](AutoDevOps%20AI%20workflow%20and%20runner/AutoDevOps_Workflow_and_Setup_Guide.pdf): printable setup guide.
- `AutoDevOps AI workflow and runner/runner/`: Python service, Docker sandbox, test reporter, review helper, and tests.
- `AutoDevOps AI workflow and runner/n8n-security/`: pinned n8n image recipe, webhook patch, and version verifier.

## Quick setup

Read the [setup guide](AutoDevOps%20AI%20workflow%20and%20runner/AUTODEVOPS_SETUP_GUIDE.md) first. Install Docker Desktop and Python on a trusted Windows computer. Build the reviewed n8n security image and runner sandbox, run n8n with a persistent volume bound to localhost, import the workflow JSON, and create fresh webhook, OpenRouter and runner credentials. Keep the workflow unpublished while testing authentication, invalid input, allowed and rejected paths, and a valid demo request.

The JSON alone is not a complete installation. The runner and `n8n-security` source folders, built Docker images and fresh credentials are required too.

## Scope and limitations

Public repositories can be added to the explicit allowlist in `runner/repositories.json`. Each entry defines exact editable source files, a folder and suffix for new test files, and an optional required test. Existing tests stay protected. Private repositories still need a separate GitHub authentication design; other languages or dependencies need a reviewed test image and command. Repository code and AI output are untrusted. The runner controls Docker on its host; sandbox restrictions reduce risk but cannot eliminate it. The Windows setup requires the computer, Docker and runner to be running and the user to remain signed in. It is not a hosted 24/7 service.

The n8n webhook patch is tied to one upstream version and source hash; re-review it on every upgrade. Repository context sent to the AI is bounded and may be partial, and configured tests may miss defects. Review every proposed patch. Issue text and selected repository context are sent to OpenRouter; confirm its data handling is acceptable for the repository.

