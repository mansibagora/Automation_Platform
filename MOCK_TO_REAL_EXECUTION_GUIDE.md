# Mock-to-Real Execution Guide (GitHub.com + GitHub Actions + Ansible)

All required **backend and frontend code changes are already implemented and tested** in this repository:
- `backend/config.py`: Added `github_run_lookup_attempts`, `github_run_lookup_delay_seconds`, and `github_send_portal_metadata_inputs`.
- `backend/github_service.py`: Fixed `inputs` mapping (prevents HTTP `422`), added retry/timestamp matching for `github_run_id` capture, added `run_id` recovery & per-automation `github_repo` support in `sync_execution_status`, added real `/jobs` log summary fetching, and added `check_github_connectivity()`.
- `backend/main.py`: Added admin-only `GET /api/v1/github/health` endpoint.
- `frontend/src/pages/Executions.tsx`: Added 10-second auto-polling for `QUEUED` / `RUNNING` executions.
- `FORCE_MOCK_MODE=true` remains intact as an instant fallback.

You only need to perform the **GitHub + Client Environment configuration steps** below.

---

## Step 1: GitHub.com PAT & Workflow Inspection *(GitHub.com & Client Terminal)*

### 1.1 Create a GitHub Personal Access Token (PAT)
- **WHERE**: `github.com` (Browser) → **Profile Icon → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**
- **WHAT**:
  - **Repository access**: **Only select repositories** → select your Ansible repository.
  - **Repository permissions**:
    - **Actions**: `Read and write` *(required to dispatch workflows and read run/job status)*
    - **Contents**: `Read-only`
    - **Metadata**: `Read-only`
  - *(If using a **Classic PAT**: select `repo` and `workflow` scopes. If your Org uses **SAML SSO**, click **Configure SSO → Authorize** next to the token.)*

### 1.2 Inspect Your Existing `.github/workflows/*.yml` Files
- **WHERE**: `github.com` → Your Ansible Repository → `.github/workflows/` (on your target branch, e.g., `main`)
- **WHAT**: Note down for every workflow:
  1. Exact filename (e.g., `hana_start.yml`) and branch name (e.g., `main`).
  2. Exact `on.workflow_dispatch.inputs` keys.
  *(GitHub returns HTTP `422 Unexpected inputs provided` if `automations.json` maps an input key not declared in the `.yml` file.)*

### 1.3 Verify Connectivity & Token from Client Linux Server
```bash
curl -sS -w "\nHTTP_STATUS:%{http_code}\n" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  "https://api.github.com/repos/YOUR_OWNER/YOUR_REPO/actions/workflows"
```
- **VERIFY**: Must return `HTTP_STATUS:200` and list your `.github/workflows/*.yml` files. (`401` = bad token, `403` = missing `Actions` permission or SSO not authorized, `404` = wrong `OWNER/REPO`).

---

## Step 2: Create a Safe Non-Destructive Test Workflow *(GitHub Repository)*

- **WHERE**: Your GitHub Repository → `.github/workflows/connectivity_test.yml` (on your target branch, e.g., `main`)
- **WHY**: Lets you verify end-to-end `workflow_dispatch`, run ID capture, auto-polling, and real log sync without touching any SAP, HANA, or Oracle server.
- **WHAT**:
  ```yaml
  name: Portal Connectivity Test

  on:
    workflow_dispatch:
      inputs:
        sid:
          description: "Target SID (test only)"
          required: true
          type: string
        action:
          description: "Operation"
          required: true
          type: string

  jobs:
    verify-dispatch:
      runs-on: ubuntu-latest # Or your self-hosted runner label
      steps:
        - name: Echo dispatch inputs
          run: |
            echo "Connectivity test succeeded."
            echo "SID=${{ inputs.sid }}"
            echo "ACTION=${{ inputs.action }}"
            sleep 5
  ```

---

## Step 3: Pull Updated Code on Client Linux Server *(Client Terminal)*

- **WHERE**: Client Linux Server application directory
- **WHAT**:
  ```bash
  git pull origin standalone-lightweight-portal
  cd frontend && npm run build
  ```
  *(If your client environment serves the frontend via Vite dev server instead of Nginx static build, skip `npm run build` and restart Vite.)*

---

## Step 4: Align `backend/automations.json` *(Client Linux Server)*

- **WHERE**: `backend/automations.json`
- **WHAT**:
  1. Ensure each real automation's `workflow_file`, `git_ref`, and `github_input_mapping` match the exact `.github/workflows/*.yml` filename, branch, and `on.workflow_dispatch.inputs` keys from Step 1.2.
  2. Temporarily add this safe test entry inside `"automations": [...]` for Step 6 validation:
     ```json
     {
       "id": "connectivity-test",
       "name": "Connectivity Test (Safe)",
       "category": "Diagnostics",
       "os": "Linux",
       "action": "START",
       "description": "Non-destructive GitHub Actions workflow_dispatch connectivity test.",
       "workflow_file": "connectivity_test.yml",
       "git_ref": "main",
       "enabled": true,
       "requires_configuration": false,
       "required_inputs": [
         {
           "name": "sid",
           "label": "Test SID",
           "type": "string",
           "placeholder": "e.g. TST",
           "regex": "^[A-Za-z0-9]{3}$",
           "description": "3-character dummy SID for connectivity test"
         }
       ],
       "optional_inputs": [],
       "github_input_mapping": {
         "sid": "sid",
         "action": "action"
       }
     }
     ```
- **VERIFY**: `python3 -m json.tool backend/automations.json > /dev/null`

---

## Step 5: Update `backend/.env` & Restart Backend *(Client Linux Server)*

- **WHERE**: `backend/.env`
- **WHAT**: Set your GitHub credentials and disable mock mode:
  ```env
  GITHUB_TOKEN=github_pat_your_actual_token_here
  GITHUB_ORG=your-github-owner-or-org
  GITHUB_REPO=your-ansible-repo-name
  GITHUB_API_BASE_URL=https://api.github.com
  GITHUB_WEB_BASE_URL=https://github.com
  GITHUB_DEFAULT_BRANCH=main
  FORCE_MOCK_MODE=false
  ```
  *(Optional: if your GitHub workflows already expect `request_id` and `dispatched_by` inputs, add `GITHUB_SEND_PORTAL_METADATA_INPUTS=true`.)*
- **RESTART BACKEND** (e.g., `systemd`):
  ```bash
  sudo systemctl restart automation-portal-backend
  ```
- **VERIFY**: Log in as an `admin` and call `GET /api/v1/github/health`:
  ```json
  {
    "mode": "REAL",
    "token_configured": true,
    "repo": "your-org/your-repo",
    "repo_accessible": true,
    "workflows_verified": true,
    "missing_workflows": []
  }
  ```
  If `missing_workflows` is non-empty, fix the `workflow_file` names in `backend/automations.json` before proceeding.

---

## Step 6: Safe End-to-End Validation *(Portal UI)*

1. Log in as a **requester** (or admin) → **Catalogue** → **Connectivity Test (Safe)** → enter `SID = TST` → **Submit Request**.
2. Log in as an **approver** (or admin) → **Approvals** → **Approve**.
3. Go to **Executions**:
   - Confirm **GitHub Run** shows a real numeric `Run #<id>` linking to `https://github.com/<owner>/<repo>/actions/runs/<id>`.
   - Wait 10–20 seconds: confirm status automatically updates `QUEUED` → `RUNNING` → `COMPLETED`.
   - Click **Logs**: confirm it shows real GitHub Run ID, status, conclusion (`success`), and job name (`verify-dispatch`).
   - Refresh the page: confirm `COMPLETED` persists from `portal.db`.

---

## Step 7: Enable Real Runs & Instant Rollback

1. **Clean up test entry**: Remove `connectivity-test` from `backend/automations.json` (and `.github/workflows/connectivity_test.yml` if desired).
2. **First real run**: Test one controlled non-production `SID` with explicit approver sign-off.
3. **Instant Rollback to MOCK mode**: Set `FORCE_MOCK_MODE=true` in `backend/.env` and restart the backend service.
