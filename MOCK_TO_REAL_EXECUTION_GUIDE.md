# Mock-to-Real Execution Guide (GitHub App + GitHub Actions)

All required **backend and frontend code changes are already implemented and tested** in this repository:
- **GitHub App Authentication (`backend/config.py`, `backend/github_service.py`)**: Generates short-lived RS256 JWTs from your GitHub App ID and `.pem` private key, automatically exchanges them for GitHub App Installation Access Tokens, and caches tokens until near expiry.
- **Single-Workflow Scope (`GITHUB_ALLOWED_WORKFLOW`)**: Real GitHub workflow triggering is currently scoped to **one** workflow file (default: `hana_start.yml`) so you can validate end-to-end execution safely before enabling additional workflows.
- **Connectivity Health Endpoint (`backend/main.py`)**: Admin-only `GET /api/v1/github/health` verifies App token exchange, repository access, and the scoped workflow.
- **Auto-Polling UI (`frontend/src/pages/Executions.tsx`)**: Automatically polls `QUEUED` / `RUNNING` executions every 10 seconds.
- **Instant MOCK Fallback (`FORCE_MOCK_MODE=true`)**: Leaves all 10 catalogue automations working in safe simulation mode when GitHub App credentials are empty or `FORCE_MOCK_MODE=true`.

Follow the step-by-step instructions below to connect the portal to a real GitHub repository using a **GitHub App**.

---

## Step 1: Create & Install a GitHub App *(GitHub.com in Browser)*

### 1.1 Create the GitHub App
1. Open [https://github.com](https://github.com) and sign in.
2. Navigate to the GitHub Apps page:
   - **Personal account:** Click your **Profile icon** (top-right) → **Settings** → **Developer settings** (left sidebar, bottom) → **GitHub Apps** → **New GitHub App**.
   - **Organization account:** Open your Organization → **Settings** → **Developer settings** (left sidebar, bottom) → **GitHub Apps** → **New GitHub App**.
3. Fill in the **Register new GitHub App** form:
   - **GitHub App name:** `Infra-Automation-Portal` *(must be globally unique on GitHub; add your org/team suffix if taken)*.
   - **Homepage URL:** `http://localhost:8001` *(or your portal's internal URL)*.
   - **Webhook:** Uncheck **Active** *(not required — the portal polls GitHub Actions status directly)*.
4. Scroll to **Permissions** → **Repository permissions** and set **only** these three:
   - **Actions:** `Read and write` *(required to trigger `workflow_dispatch` and read run/job status)*
   - **Contents:** `Read-only` *(required to read workflow definitions)*
   - **Metadata:** `Read-only` *(auto-selected)*
5. Under **Where can this GitHub App be installed?**, select **Only on this account**.
6. Click **Create GitHub App**.

### 1.2 Get Your App ID & Private Key (`.pem`)
1. On the newly created App's **General** page, look near the top for **App ID** (a number such as `123456`). Copy and save this value.
2. Scroll down to the **Private keys** section and click **Generate a private key**.
3. Your browser will download a `.pem` file (for example, `infra-automation-portal.2026-12-17.private-key.pem`). Keep this file safe and never commit it to Git.

### 1.3 Install the App & Get Your Installation ID
1. In the left sidebar of your GitHub App settings page, click **Install App**.
2. Click **Install** next to your user account or organization.
3. Choose **Only select repositories**, select your target Ansible repository (e.g. `your-org/your-ansible-repo`), and click **Install**.
4. After installation completes, look at the **URL in your browser's address bar**:
   - Example: `https://github.com/settings/installations/87654321` (or `https://github.com/organizations/your-org/settings/installations/87654321`)
   - The number at the end (`87654321`) is your **Installation ID**. Copy and save this value.

---

## Step 2: Inspect or Create Your Single Scoped Workflow *(GitHub Repository)*

Because workflow triggering is currently scoped to **one** workflow (`GITHUB_ALLOWED_WORKFLOW`), choose **either**:
- **Option A (Safe Connectivity Test First — Recommended):** Create a harmless test workflow `.github/workflows/connectivity_test.yml` that only echoes inputs without touching any SAP/HANA/Oracle server.
- **Option B (Existing Workflow):** Use your existing `.github/workflows/hana_start.yml`.

### Option A: Safe Non-Destructive Test Workflow
1. On GitHub.com, open your target repository → **Add file** → **Create new file**.
2. Name the file: `.github/workflows/connectivity_test.yml`
3. Paste:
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
4. Commit directly to your target branch (e.g. `main`).

> **Important:** Check `on.workflow_dispatch.inputs` in whichever `.yml` file you use. GitHub returns HTTP `422 Unexpected inputs provided` if `backend/automations.json` sends an input key not declared in the `.yml` file.

---

## Step 3: Place the Private Key & Install Backend Dependencies *(Client Terminal)*

1. Copy your downloaded `.pem` file into `backend/github-app.private-key.pem` and restrict its file permissions:
   ```bash
   cp /path/to/downloaded-app.private-key.pem backend/github-app.private-key.pem
   chmod 600 backend/github-app.private-key.pem
   ```
2. Install the updated Python dependencies (includes `PyJWT` and `cryptography` for GitHub App RS256 JWT signing):
   ```bash
   cd backend
   source .venv/bin/activate
   pip install -r requirements.txt
   cd ..
   ```
3. *(If serving the frontend as a static build via Nginx)* rebuild the frontend:
   ```bash
   cd frontend
   npm run build
   cd ..
   ```

---

## Step 4: Align `backend/automations.json` *(Client Terminal)*

1. Ensure the catalogue entry for your single scoped workflow matches its exact `workflow_file`, `git_ref`, and `github_input_mapping` keys.
2. If you are using **Option A (`connectivity_test.yml`)**, temporarily add this entry inside `"automations": [...]` in `backend/automations.json`:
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
3. Validate JSON syntax:
   ```bash
   python3 -m json.tool backend/automations.json > /dev/null && echo "JSON valid"
   ```

---

## Step 5: Configure `frontend/.env` & `backend/.env` and Verify Connectivity *(Client Terminal)*

Only **two** `.env` files are read by the running application (the root `.env.example` is only a reference template):
- **`frontend/.env`** (read by `frontend/vite.config.ts`)
- **`backend/.env`** (read by `backend/config.py`)

1. Ensure **`frontend/.env`** is configured to host the frontend on port `8001` and proxy API calls to the backend on port `8000`:
   ```env
   VITE_PORT=8001
   VITE_API_PROXY_TARGET=http://127.0.0.1:8000
   VITE_API_BASE_URL=
   VITE_DEFAULT_USER=engineer_user
   ```

2. Open **`backend/.env`** and set your client GitHub App, repository, branch, and CORS values:
   ```env
   PORTAL_HOST=0.0.0.0
   PORTAL_PORT=8000
   PORTAL_DB_PATH=portal.db
   CATALOGUE_PATH=automations.json

   # GitHub App & Repository Configuration
   GITHUB_APP_ID=123456
   GITHUB_INSTALLATION_ID=87654321
   GITHUB_PRIVATE_KEY_PATH=github-app.private-key.pem
   GITHUB_ORG=your-github-owner-or-org
   GITHUB_REPO=your-ansible-repo-name
   GITHUB_DEFAULT_BRANCH=main
   GITHUB_BRANCH_OVERRIDE=
   GITHUB_ALLOWED_WORKFLOW=connectivity_test.yml
   FORCE_MOCK_MODE=false

   # GitHub Enterprise Server (keep defaults for github.com)
   GITHUB_API_BASE_URL=https://api.github.com
   GITHUB_WEB_BASE_URL=https://github.com

   # Security & Roles
   PORTAL_SECRET_KEY=replace-with-a-secure-random-string
   DESIGNATED_APPROVER=approver_user
   CORS_ORIGINS=http://localhost:8001,http://127.0.0.1:8001
   ```
   - *(Using Option B? Set `GITHUB_ALLOWED_WORKFLOW=hana_start.yml` instead. Leave `GITHUB_ALLOWED_WORKFLOW=` empty to allow all enabled workflows in `backend/automations.json`.)*
   - *(If your workflow expects `request_id` and `dispatched_by` inputs, add `GITHUB_SEND_PORTAL_METADATA_INPUTS=true`.)*

2. Start or restart the backend:
   - **Local / Dev terminal:**
     ```bash
     cd backend
     .venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
     ```
   - **Linux `systemd` service:**
     ```bash
     sudo systemctl restart portal-backend
     ```

3. Verify GitHub App authentication and workflow visibility via `curl`:
   ```bash
   # 1. Log in as admin to obtain a portal Bearer token
   TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
     -H "Content-Type: application/json" \
     -d '{"email":"mansi.bagora@matthey.com","password":"YOUR_ADMIN_PASSWORD"}' \
     | python3 -c "import sys, json; print(json.load(sys.stdin)['access_token'])")

   # 2. Check GitHub App connectivity
   curl -s http://localhost:8000/api/v1/github/health \
     -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
   ```
   Expected output:
   ```json
   {
     "mode": "REAL",
     "github_app_configured": true,
     "token_acquired": true,
     "repo": "your-org/your-repo",
     "allowed_workflow": "connectivity_test.yml",
     "repo_accessible": true,
     "workflows_verified": true,
     "github_workflows_count": 1,
     "missing_workflows": []
   }
   ```
   - If `token_acquired` is `false`: verify `GITHUB_APP_ID`, `GITHUB_INSTALLATION_ID`, and `GITHUB_PRIVATE_KEY_PATH`.
   - If `repo_accessible` is `false`: ensure the GitHub App is installed on `GITHUB_REPO`.
   - If `missing_workflows` is non-empty: ensure `GITHUB_ALLOWED_WORKFLOW` matches the exact filename in `.github/workflows/`.

---

## Step 6: Client-Side Testing *(Portal UI)*

1. Open the portal in your browser at `http://localhost:8001`.
2. **Submit Request:**
   - Sign in as a **requester** (or `admin`).
   - Go to **Catalogue** → select **Connectivity Test (Safe)** (or **HANA Start**).
   - Enter `SID = TST` (or `HDB` + instance number `00`) → click **Submit Request**.
3. **Approve & Trigger:**
   - Sign in as an **approver** (or `admin`).
   - Go to **Approvals** → click **Approve** → **Confirm APPROVE**.
4. **Verify Execution & Status Sync:**
   - Go to **Executions**.
   - Confirm **GitHub Run** displays a real numeric `Run #<id>` linking to `https://github.com/<owner>/<repo>/actions/runs/<id>`.
   - Wait 10–20 seconds (or click **Sync**): confirm status transitions `QUEUED` → `RUNNING` → `COMPLETED`.
   - Click **Logs**: confirm it shows the real GitHub Run ID, status, conclusion (`success`), and job summary.
   - Refresh the browser page to confirm `COMPLETED` persists in `portal.db`.
5. **Verify Single-Workflow Scope Guard:**
   - Submit and approve any other automation (e.g. `Oracle Start`). Confirm it is blocked cleanly in `REAL` mode without triggering GitHub Actions.

---

## Step 7: Switch to Production Workflow & Instant Rollback

1. When ready for your production workflow, set `GITHUB_ALLOWED_WORKFLOW=hana_start.yml` in `backend/.env` and restart the backend.
2. Remove the temporary `connectivity-test` entry from `backend/automations.json` (and `.github/workflows/connectivity_test.yml` if desired).
3. **Instant Rollback to MOCK Mode:** Set `FORCE_MOCK_MODE=true` in `backend/.env` and restart the backend. All 10 catalogue automations immediately run in safe simulation mode.
