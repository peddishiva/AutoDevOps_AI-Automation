# AutoDevOps AI — workflow and setup guide

This guide explains the current version, what it can do, and how a technical operator can set it up on a separate Windows computer. It describes the included demo configuration; use with another repository requires the changes described below and a new test cycle.

## 1. What this automation does

AutoDevOps AI receives a description of a software issue through an authenticated web request. It obtains a snapshot of an approved public GitHub repository, asks an AI model to propose a code patch, and tests that patch in an isolated container. It returns the proposed patch and a summary of the test result to the caller.

The purpose is to help developers investigate and prepare fixes more quickly while keeping a person in control of the final change. The automation does not watch GitHub issues by itself: a person, application, or separate automation must send the issue details to its webhook.

It **does not commit, push, open a pull request, merge, or deploy**. The developer reviews and applies any accepted change separately. A passing result means the configured tests passed; it does not prove that every requirement or possible bug is covered.

## 2. How the workflow runs

1. **Receive:** An application sends an HTTP POST containing issue details and a secret header to the n8n webhook.
2. **Check input:** n8n validates the request. Invalid information receives an error instead of starting an AI job.
3. **Retrieve context:** The local runner checks the repository against its allowlist, retrieves a bounded snapshot from GitHub, and records the exact base commit.
4. **Generate:** n8n sends the issue and selected repository context to OpenRouter. The chosen model proposes a patch. Repository context may be partial, and this data is sent to an external AI provider; the repository owner must approve that use of its data.
5. **Check and test:** The runner checks the patch's format and allowed paths, then tests it against the saved snapshot in a restricted Docker container. Repository code and AI output are untrusted; the container has no network, no host mounts or Docker socket, and runs with resource restrictions.
6. **Repair if needed:** If the configured validation fails, n8n can request up to two additional repair proposals. Each attempt is tested against the same base snapshot.
7. **Return:** n8n returns a status, proposed patch, changed files, base commit, safe test summary, retry information and a human-review requirement. Failures are reported rather than represented as successful fixes.
8. **Human review:** A developer reviews the exact patch and base commit, independently checks important behavior, then decides whether to apply it through their normal development process.

```mermaid
flowchart LR
    A[Issue request] --> B[Authenticated webhook]
    B --> C[Input and repository checks]
    C --> D[Snapshot at fixed commit]
    D --> E[AI proposes patch]
    E --> F[Restricted container tests]
    F -->|Failed, up to two retries| E
    F --> G[Patch and test summary]
    G --> H[Human review and decision]
```

## 3. Current scope and limitations

- The runner supports **public** GitHub repositories listed in `runner/repositories.json`. Operators may add repositories from any GitHub account by adding an explicit policy entry; the workflow payload cannot add itself to the allowlist. Private repositories need a separate GitHub authentication design.
- It permits a change to `validation-demo/index.js` and new files matching `validation-demo/test/*.test.js`; existing tests are protected. The required test is `validation-demo/test/add.test.js`.
- The current sandbox supports this demo's Node built-in tests. Other languages, dependencies, builds, or test frameworks need a separately reviewed test image and entrypoint.
- Only a limited selection of repository files is sent as AI context, so the model may miss information. AI can fail, propose an incorrect change, or be unavailable; the workflow cannot guarantee a solution.
- The sandbox and test reporter reduce risks, but they do not prove a patch is safe. Reviewers must independently review and verify changes.
- The reference installation runs while its Windows user is signed in and Docker Desktop is running. It is not a 24/7 hosted service.

## 4. Prerequisites and project files

The JSON is the **n8n workflow definition**, not the entire service. Keep these project files together:

1. `sanitized version.json` and this guide.
2. The `runner` source files: `server.py`, `supervisor.py`, `review_patch.py`, `Dockerfile`, `container_stage.py`, `container_validate.py`, and `node_reporter.cjs`.
3. The reviewed n8n security-image files: `n8n-security/Dockerfile`, `patch-webhook.js`, and `verify-webhook.js`.

Do not transfer an existing `runner/.state` folder, n8n database, backups, credential store, tunnel configuration, or secret keys to a fresh installation. Those contain private runtime state. The JSON was prepared without credential references; check it again before redistributing. n8n itself can automatically select an existing credential when a workflow is imported, so inspect all credential fields after import.

For the steps below, the system needs Windows with Docker Desktop and its Linux container engine running, Python 3, internet access to GitHub and OpenRouter, an OpenRouter account and API key, and an n8n administrator account. A dedicated ngrok account or another properly secured HTTPS ingress is needed only for remote requests. This is an operator setup, not an automatic installer.

### Docker Desktop and computer preparation

1. Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/) from Docker's official site. Complete its Windows and WSL 2 prerequisites as required by the installer. Restart Windows if requested.
2. Start Docker Desktop from the Start menu and wait until its engine is running. Select the Linux container engine; the included images use Linux containers.
3. Open PowerShell and check the tools and available space:

   ```powershell
   docker --version
   docker version
   docker info --format '{{.OSType}}'
   python --version
   Get-PSDrive C
   docker system df
   ```

   `docker version` should show a server as well as a client, and the operating system should be `linux`. If only the client is shown, start Docker Desktop and wait for the engine. `docker system df` displays Docker storage usage; make sure there is enough free disk space for images, snapshots and backups. No automatic cleanup is performed by this guide.
4. Create a folder such as `C:\AutoDevOps` and place the project files there. Do not place private credentials in this folder except in the protected runtime locations created by the applications. Use a separate n8n volume and unused ports; check an existing installation before starting another container.

## 5. Prepare n8n

1. Put the supplied files in a project folder, for example `C:\AutoDevOps`, retaining the `runner` and `n8n-security` subfolders.
2. Install and start Docker Desktop. Install Python 3 and confirm `docker --version` and `python --version` work in PowerShell.
3. The reference uses n8n **2.46.6** with a custom, version-specific webhook header-redaction patch. The patch removes the `X-AutoDevOps-Key` header from this workflow's execution data after successful authentication. It is not a standard n8n feature. Build and review it from the project root:

   ```powershell
   cd C:\AutoDevOps
   docker build -t autodevops-n8n-security:test n8n-security
   ```

   The build must pass its synthetic authentication and header-removal checks. On a version or source mismatch, stop and have a developer review the patch; do not silently bypass the check. Review the base image, updates, and supply-chain policy for the target environment.
4. Create a **new** persistent n8n volume and start the n8n instance bound to localhost. This example is for a fresh computer where port 5678 and container name `n8n-autodevops` are unused:

   ```powershell
   docker volume create n8n_autodevops_data
   docker run -d --name n8n-autodevops --restart unless-stopped -p 127.0.0.1:5678:5678 -e N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS=true -v n8n_autodevops_data:/home/node/.n8n autodevops-n8n-security:test
   ```

5. Open `http://127.0.0.1:5678`, create an n8n owner account, and keep its password private. Preserve the n8n configuration and encryption key together with the database in encrypted backups. For other hosting or n8n versions, follow the [n8n Docker documentation](https://docs.n8n.io/deploy/host-n8n/install-options/install-using-docker-compose/) and retest the security patch.

### Build the n8n security image from scratch

The `n8n-security` folder contains a small custom image recipe and a version-specific patch. To recreate this component from a blank project, use this process:

1. Pick and pin an exact n8n version. Start from that version's official container image; do not build from a floating `latest` tag.
2. Run the image and locate the installed Webhook node's Header Auth implementation and the point where authentication succeeds. Record a cryptographic hash of the exact source file you reviewed.
3. Write a patch that removes only the authenticated webhook header from the request object **after successful authentication**, and only for the intended webhook path. Preserve normal authentication behavior and all other headers and routes.
4. Add a verifier that checks the source hash before patching, fails the build if the upstream source changed, and runs synthetic valid and invalid authentication cases. Do not assume a patch for one n8n version works on another.
5. Put the pinned base image, patch script and verifier in `n8n-security/`; build from the project root:

   ```powershell
   docker build --pull=false -t autodevops-n8n-security:test n8n-security
   ```

6. Require the build verifier to pass. Start a disposable n8n container from that image and confirm `/healthz`, the editor's authentication behavior, and that the webhook secret is removed from successful trigger data while invalid credentials are still rejected. Keep the editor private and bind its host port to `127.0.0.1`.

This is a custom patch to n8n internals, not an official n8n extension point. Recheck the code, source hash, tests, and container image for every n8n update. If the exact behavior cannot be verified against the chosen version, stop and use a supported design instead of applying an unverified patch.

## 6. Import the workflow

1. Sign in to your n8n instance.
2. Create a **new workflow**. Open its **More actions** menu (three dots), choose **Import → From file**, and select `sanitized version.json`. The wording can vary by n8n version; see [n8n's import guide](https://docs.n8n.io/build/manage-workflows/export-and-import/).
3. Save the new workflow. Keep it **unpublished** while configuring and testing.
4. Inspect all eight credential-bearing nodes listed below. If n8n automatically selects any pre-existing credential, replace it with the appropriate credential for this installation.
5. Check that execution saving remains disabled in workflow settings until an operator has reviewed sensitive-data handling and retention.

## 7. Create three credentials

Create these in your n8n instance. Never put secrets in JSON, issue bodies, screenshots, chat, source control, or documentation. The [n8n Header Auth documentation](https://docs.n8n.io/integrations/builtin/credentials/httprequest/#using-header-auth) explains the credential fields.

### A. Webhook credential

1. In PowerShell on the target computer, generate a random secret into the clipboard:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))" | Set-Clipboard
   ```

2. Save it securely in a password manager, then in n8n choose **Credentials → Add credential → Header Auth**.
3. Set **Name** to `X-AutoDevOps-Key` and **Value** to the generated secret. Give the credential a recognizable name such as `AutoDevOps Webhook Auth` and save it.
4. Open **Receive Issue from V1**, keep **Authentication = Header Auth**, and select `AutoDevOps Webhook Auth`. The caller must send that same secret as the `X-AutoDevOps-Key` header.
5. Clear the clipboard when finished. The webhook secret and the runner token below must be different.

### B. OpenRouter credential

1. Sign in to [OpenRouter](https://openrouter.ai/) and create an API key in the account. Set a suitable spending limit and review the model, pricing, privacy terms and data policy.
2. In n8n create another **Header Auth** credential named `AutoDevOps OpenRouter Auth`. Set **Name** to `Authorization` and **Value** to `Bearer ` followed by the OpenRouter API key. Save it privately.
3. Select this credential in **Generate Patch Proposal (OpenRouter)**, **Generate AI Repair Patch - Retry 1**, and **Generate AI Repair Patch - Retry 2**. These nodes use Generic Credential Type / Header Auth. Do not place the key in a normal header field.

### C. Runner credential

Create it after the runner has started in the next section. Its header is `X-Runner-Token`; the runner generates its own random value. This token is independent of the webhook and OpenRouter secrets.

## 8. Build and start the local runner

### What to implement when recreating the runner

The runner is a small host service plus a separate test image. To recreate it without copying the supplied source, implement and review these parts in order:

1. **HTTP service:** use a small service that listens only on `127.0.0.1:8787`. Implement `/health` and `/ready` without authentication for local health checks; require a separate random `X-Runner-Token` on `/context` and `/validate`. Limit request size, reject malformed JSON, cap concurrent work, return fixed safe errors, and avoid logging headers, request bodies, issue text, patches, test output, or secrets.
2. **Repository policy:** validate owner, repository, branch, issue fields, and a stable request ID before network or AI work. Keep an explicit owner/repository allowlist. Fetch only public GitHub repositories over HTTPS, pin each job to a commit, bound archive size and extracted file count, reject traversal/symlinks/special files, and omit protected paths such as secrets, CI, deployment and environment files.
3. **Context selection:** build a deterministic, size-limited context from the snapshot. Include relevant source and project metadata such as package manifests and test instructions only when explicitly allowed. Return a clear `contextPartial` indicator when files or bytes exceed the limit; never claim the AI saw the whole repository.
4. **Patch policy and idempotency:** accept only a complete unified diff, cap its size and number of files, canonicalize every path, and independently enforce the allowlist in the runner (do not rely on AI or n8n validation alone). Store the base commit and request/attempt records locally. Reuse a request ID only for retries of the same event; reject changed payloads under an existing ID and limit the number of distinct repair attempts.
5. **Sandbox image:** create `runner/Dockerfile` with only the fixed test tools needed by the approved repository. Use a fixed entrypoint that accepts staged files and a patch, checks and applies the patch, runs a trusted test command, and emits a small structured summary. Never run a test command supplied by the AI or issue text.
6. **Fresh isolated execution:** for every attempt, create a new Docker container with no network, host mounts, Docker socket, or credentials; read-only root; a non-root UID; dropped capabilities; `no-new-privileges`; CPU, memory, process, disk and time limits; and bounded temporary filesystems. Send a bounded archive over stdin, collect only the structured summary, and remove the container in a `finally` cleanup path. Treat leftover containers after a crash as an operator incident; do not blindly prune Docker.
7. **Result contract and recovery:** distinguish rejected input, failed tests, AI failure and runner infrastructure failure. Return only changed paths, base commit, patch, retry count and safe test counts/status. Save enough local state to detect duplicate work and interrupted attempts; never replay interrupted repository code automatically.
8. **Tests before use:** write unit tests for invalid input, path traversal, protected paths, wrong tokens, duplicate IDs, attempt limits, safe logs, and failure reporting. Add opt-in Docker integration tests for a passing patch, failing patch, no tests, untrusted output and container cleanup. Test with synthetic fixtures first, then run an authenticated end-to-end request against a disposable public demo repository.

The supplied implementation starts with one public Node demo repository. Add other public repositories through `runner/repositories.json`, and review the file and test policy before use. The supported test commands are Python `unittest` and Node's built-in test runner; dependencies are not installed.

1. From the project root, build the sandbox and inspect its locally built image ID:

   ```powershell
   cd C:\AutoDevOps
   docker build -t autodevops-runner:local runner
   docker image inspect --format '{{.Id}}' autodevops-runner:local
   ```

2. Review the Dockerfile and the resulting image. In `runner/server.py`, replace the `IMAGE` value with that reviewed image ID. The existing pinned ID is specific to the original build and must not be assumed to exist or be trusted on another machine. If backup/restore tools are separately adapted, their image ID checks must be updated together and retested too.
3. Start the runner for the initial setup:

   ```powershell
   python runner/server.py
   ```

   Leave this window running while testing. The runner listens on `127.0.0.1:8787` and creates `runner/.state/runner-token` on first start. Protect this state folder. Do not expose the runner or its Docker access publicly. A reviewed, windowless supervisor/startup task can be configured later for signed-in operation.
4. In a **second** PowerShell window, check the runner:

   ```powershell
   Invoke-RestMethod http://127.0.0.1:8787/health
   Invoke-RestMethod http://127.0.0.1:8787/ready
   ```

   `/ready` must report ready; it checks the image but does not replace an end-to-end test.
5. Privately copy the freshly generated token, using the actual project path:

   ```powershell
   Get-Content -Raw -LiteralPath 'C:\AutoDevOps\runner\.state\runner-token' | Set-Clipboard
   ```

6. In n8n create a **Header Auth** credential named `AutoDevOps Runner Auth`, with **Name** `X-Runner-Token` and **Value** set to the copied token. Save it and clear the clipboard.
7. Select it on all four nodes: **Retrieve Repository Context (Sandbox Service)**, **Apply Patch and Run Tests in Isolated Runner**, **Apply Retry 1 and Run Tests in Isolated Runner**, and **Apply Retry 2 and Run Tests in Isolated Runner**.
8. These nodes use `http://host.docker.internal:8787` so n8n in Docker Desktop can reach the Windows host. Confirm container-to-host connectivity in the target environment. Other operating systems or network topologies need reviewed local routing; do not expose port 8787 to the public internet as a workaround.

### How the isolated test space is created and used

You do **not** need to create a separate Windows partition, virtual machine or sandbox folder for every run. Docker Desktop provides the Linux container environment. The host runner automatically creates a fresh temporary container for each validation attempt using the reviewed `autodevops-runner:local` image ID. Docker stores its images and container resources under its configured Docker Desktop storage; the runner stores its local request database and repository snapshots separately in `runner/.state`.

The n8n container and the sandbox test container have different jobs. n8n receives the request and coordinates the workflow. The Windows host runner obtains the approved public repository snapshot and calls Docker. The temporary sandbox receives a bounded archive of that snapshot and the proposed patch through the runner; it applies the patch and runs the fixed test entrypoint. AI-generated commands are not executed as test instructions. The result returns to the runner and then to n8n.

For each sandbox container, the runner configures these restrictions:

- No container network (`--network=none`), no host bind mounts, no Docker socket, and no credentials passed into the sandbox.
- Read-only root filesystem, Linux user `1000:1000`, all capabilities dropped, and `no-new-privileges`.
- Up to 512 MiB memory, one CPU, 128 processes, and a bounded file-size limit. These are sandbox limits, not guaranteed overall limits for Docker Desktop or the whole computer.
- Temporary writable `/work` and `/tmp` filesystems sized 96 MiB and 16 MiB respectively, with `noexec` and `nosuid`. Staged test data is temporary; the runner's host-side snapshot and request database remain in `runner/.state` and require a separate retention policy.
- After the attempt, the runner tries to remove the temporary container. A crash can leave a container behind; inspect it before any cleanup. Every retry starts with the same saved base snapshot in a fresh container.

These settings reduce risk but are not a guarantee of safety. Repository code still executes inside the sandbox, and the host runner itself has privileged access to Docker. Use an appropriately trusted host and keep the host runner private. Human review and independent verification remain necessary.

### Verify the services and sandbox

Run these commands from a second PowerShell window while Docker Desktop, n8n and the runner are running:

```powershell
docker ps --filter 'name=n8n-autodevops'
docker image inspect autodevops-runner:local --format '{{.Id}}'
Invoke-RestMethod http://127.0.0.1:5678/healthz
Invoke-RestMethod http://127.0.0.1:8787/ready
docker exec n8n-autodevops node -e "fetch('http://host.docker.internal:8787/ready').then(r=>{console.log('Runner HTTP status:',r.status);if(!r.ok)process.exitCode=1}).catch(()=>{console.log('Runner unreachable');process.exitCode=1})"
```

The n8n health check should report `ok`, the runner should report `ready`, and the container-to-host check should report HTTP 200. The runner's `/ready` only checks whether the configured image can be inspected; it does not exercise a full patch. If the container cannot reach the runner, review Docker Desktop and host networking for this machine and test again. Do not open the runner to the public internet to work around a connection failure.

To run the included runner tests with the reviewed sandbox image, from the project folder use:

```powershell
$env:RUN_DOCKER_TESTS = '1'
python -m unittest discover -s runner -v
Remove-Item Env:RUN_DOCKER_TESTS
```

These tests use generated fixtures. A passing test suite and `/ready` do not replace the authenticated end-to-end webhook test in section 10. During an attempt, `docker ps` may show a short-lived sandbox; it may finish and disappear before you can see it. To inspect a running container, use `docker inspect <container-id>` only for a container you have identified. Avoid printing untrusted test logs or secrets. Do not use `docker system prune` as a troubleshooting step: it may remove unrelated resources.

For a planned stop, stop sending new requests and let active validations finish. Stop the foreground runner with **Ctrl+C** in its own PowerShell window. To stop and later restart this guide's n8n container while retaining its named data volume, use `docker stop n8n-autodevops` and `docker start n8n-autodevops`. Confirm health after restarting. Do not run two n8n containers against the same volume at the same time.

## 9. Choose the repository and tests

### Add a public repository

1. Open `runner/repositories.json` and add an entry whose key is `GitHubOwner/RepositoryName`, for example `team-name/project-name`. Do not add a wildcard or accept repository names directly from webhook payloads.
2. Set `allowedFiles` to exact relative paths for source files AI may propose to change. Keep CI, deployment, environment, credential, infrastructure and existing test files out of this list.
3. Set `newTestDirectory` and `newTestSuffix` to the one directory and filename suffix allowed for **new** tests. The runner rejects changes to existing test files.
4. Set `requiredTestFile` to a test file in that directory and with the configured suffix when every patch must run it; use an empty string only when no single required file is appropriate. A configured required test selects Node's built-in test runner. Without one, the runner detects Python `unittest` or Node built-in tests.
5. Confirm the files exist in the public repository, review the policy, and restart the runner so it reloads the configuration. Test both an allowed file and a rejected repository/path. Keep `runner/repositories.json` with the runner when building or copying the project.

The runner downloads public source only. It does not install `npm`/`pip` dependencies, run build scripts, or support arbitrary test commands. Projects needing those capabilities require a reviewed custom sandbox image and fixed test entrypoint. A private repository requires a separately designed GitHub credential flow; adding it to this file alone will not enable access. The n8n workflow performs syntax checks, while the runner's configuration is authoritative for repository permission.

## 10. Test before publishing

1. Confirm n8n and the runner are healthy, the three installation credentials are selected on the correct nodes, the permitted repository and test policy are correct, and the workflow is saved.
2. Open **Receive Issue from V1**, choose **Test URL**, and click **Listen for test event** or **Execute workflow**. The test listener is temporary. Use the exact URL shown in the node; for a local default setup it ends in `/webhook-test/autodevops-v2`.
3. Send an authenticated POST with JSON content. Example body for the supplied demo:

   ```json
   {
     "repoOwner": "peddishiva",
     "repoName": "AutoDevOps_AI-Automation_dummy",
     "baseBranch": "main",
     "issueNumber": 1,
     "title": "Handle numeric strings in add",
     "body": "Update validation-demo/index.js so numeric strings are converted to numbers before addition. Preserve other behavior and existing tests.",
     "requestId": "demo-event-unique-001"
   }
   ```

   Set `Content-Type: application/json` and `X-AutoDevOps-Key` to the configured secret in the HTTP client. Enter it privately rather than recording it in a command or script. Use a new, unique `requestId` for each new issue event; a duplicate can receive HTTP 409. Do not send credentials or confidential material in the issue body.
4. Verify these cases separately, reactivating the temporary listener if necessary: no or wrong secret is rejected; missing required fields return HTTP 400; a valid request can return HTTP 200 with `validation_passed`, a patch, approved changed files, test evidence and `humanReviewRequired`. A valid request can also fail if the provider, model or tests fail—investigate rather than presenting a failure as a pass. Verify disallowed repository and path rejection too.
5. Read and review the returned patch and base commit. You can use `python runner/review_patch.py --help` for the local review tool. Approval in this tool does not itself apply or publish anything.

For a local demo, the following PowerShell example prompts for the webhook secret without displaying it. First start the test listener, then run it in a second PowerShell window. It generates a new request ID on each run:

```powershell
$webhookUrl = 'http://127.0.0.1:5678/webhook-test/autodevops-v2'
$privateInput = Read-Host 'Webhook secret' -AsSecureString
$secretHandle = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($privateInput)
try {
    $webhookSecret = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($secretHandle)
    $issue = @{
        repoOwner = 'peddishiva'
        repoName = 'AutoDevOps_AI-Automation_dummy'
        baseBranch = 'main'
        issueNumber = 1
        title = 'Handle numeric strings in add'
        body = 'Update validation-demo/index.js so numeric strings are converted to numbers before addition. Preserve existing tests.'
        requestId = 'demo-' + [guid]::NewGuid().ToString('N')
    }
    $response = Invoke-WebRequest -Uri $webhookUrl -Method Post -ContentType 'application/json' -Headers @{'X-AutoDevOps-Key' = $webhookSecret} -Body ($issue | ConvertTo-Json -Compress) -UseBasicParsing -TimeoutSec 420
    $result = $response.Content | ConvertFrom-Json
    [pscustomobject]@{HttpStatus = [int]$response.StatusCode; WorkflowStatus = $result.status; ChangedFiles = ($result.changedFiles -join ', '); PatchPresent = [bool]$result.patch; HumanReviewRequired = $result.humanReviewRequired} | Format-List
} catch {
    if ($_.Exception.Response) { 'HTTP status: ' + [int]$_.Exception.Response.StatusCode } else { 'Request failed; check the local services and listener.' }
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($secretHandle)
    Remove-Variable webhookSecret,privateInput -ErrorAction SilentlyContinue
}
```

The summary does not print the patch. Use a secured HTTP client to retain the full response privately when performing the actual review. For a production test after publication, use the exact production URL shown by the n8n instance; do not send the secret to an untrusted URL.

## 11. Optional remote access and production use

For remote callers, configure your own HTTPS domain or tunnel. Keep the n8n editor local or behind a separately secured access layer. Restrict the public ingress to POST requests on the required AutoDevOps webhook paths; disable local request inspection and review the tunnel provider's cloud capture/export settings. Use your own domain for this installation. Any installation-specific tunnel startup scripts are not portable without review.

After completing security review, credential setup, test cases, monitoring and a restore test, publish the workflow. Obtain the **Production URL** from the webhook node and test the production route with the same rejection and success cases. Unpublish it to stop production requests. Do not publish a second copy at the same path in the same n8n instance.

## 12. Operations, backups and troubleshooting

- **Daily operation:** The computer, Docker Desktop, n8n, local runner, and any configured tunnel must be running. Availability ends when dependencies stop or the Windows session ends unless a system administrator builds a different service deployment.
- **Backup and recovery:** Create encrypted backups of the n8n volume, n8n encryption configuration, runner state and reviewed configuration; protect backup credentials separately. Test restoration in isolation. Existing backup scripts from another installation contain machine-specific paths, container names, image IDs and repository assertions; do not run them unchanged on this system. The system operator must adapt and test a backup plan for its own environment. Local-only backups do not protect against loss of the computer.
- **Data handling:** The runner keeps local snapshot/cache state until it is cleaned according to a reviewed retention process. Safe summaries omit raw test output, which reduces accidental secret exposure but can limit debugging detail. Restrict access to n8n, the runner and backup data.
- **401/403:** Check the correct webhook secret and repository policy; do not print the secret.
- **400:** Check the request fields and content type.
- **409:** The request ID may already have been used. Inspect the original result before submitting a new issue event.
- **429 or 502:** Check provider limits, OpenRouter configuration, local runner readiness and network access; distinguish infrastructure failures from failed tests.
- **No valid patch or failed validation:** Review the issue description, allowed paths, base commit, context and configured tests. A developer may need to solve the issue manually.

## Production readiness

Before calling an installation production ready, confirm the environment, approved repository, data policy, responsible operator, support and availability expectations, credential ownership, tested sandbox policy, successful end-to-end tests, and a tested recovery plan. This guide and the sanitized JSON do not by themselves establish those outcomes on a new computer.

