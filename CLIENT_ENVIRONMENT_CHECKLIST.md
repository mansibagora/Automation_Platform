# Client Environment Configuration Checklist: What to Check & Update

This checklist contains everything you need to review and configure before running or handing over the **Lightweight Infrastructure Automation Portal** in a customer's environment.

---

## 📋 Quick Configuration Summary Matrix

| Setting | Configuration File | Default Value | What to Update For Client |
| :--- | :--- | :--- | :--- |
| **GitHub Organization & Repo** | `backend/.env` | `GITHUB_ORG=`, `GITHUB_REPO=` | Set `GITHUB_REPO=org/repo` (or `GITHUB_ORG` + `GITHUB_REPO`) |
| **GitHub App Credentials** | `backend/.env` | `GITHUB_APP_ID=`, `GITHUB_INSTALLATION_ID=`, `GITHUB_PRIVATE_KEY_PATH=` | GitHub App with `Actions: Read & write`, `Contents: Read-only`, `Metadata: Read-only` |
| **Scoped Workflow** | `backend/.env` | `GITHUB_ALLOWED_WORKFLOW=hana_start.yml` | Single GitHub Actions workflow filename currently allowed for real dispatch |
| **GitHub Enterprise URLs** | `backend/.env` | `https://api.github.com`, `https://github.com` | Override `GITHUB_API_BASE_URL` & `GITHUB_WEB_BASE_URL` for GHES |
| **Global Branch Override** | `backend/.env` | `GITHUB_BRANCH_OVERRIDE=` | Set to `master` or `prod` to override all `git_ref` entries globally |
| **Simulation / Mock Mode** | `backend/.env` | `FORCE_MOCK_MODE=false` | Set `true` to force dry-run simulation even with token configured |
| **Catalogue & DB Paths** | `backend/.env` | `automations.json`, `portal.db` | Set absolute paths on RHEL if stored outside app dir (e.g. `/var/lib/portal/`) |
| **Workflow Definitions** | `backend/automations.json` | 10 predefined workflows | Edit or append JSON entries (zero Python/React code changes needed) |
| **Backend Host & Port** | `backend/.env` | `PORTAL_HOST=0.0.0.0`, `PORTAL_PORT=8000` | Change if port 8000 is occupied (e.g. `8080`) |
| **Frontend Proxy & API URL** | `frontend/.env` | `VITE_API_PROXY_TARGET=http://127.0.0.1:8000` | Update `VITE_PORT`, `VITE_API_PROXY_TARGET`, or `VITE_API_BASE_URL` |
| **Allowed CORS Domains** | `backend/.env` | `http://localhost:5173,...` | Add client internal IP or hostname |
| **Portal Secret Key** | `backend/.env` | `portal-dev-secret-key...` | Generate a secure random string |
| **Designated Approver & Default User** | `backend/.env` / `frontend/.env` | `approver_user` / `engineer_user` | Match usernames in `users` table |
| **Initial Admin Accounts** | `backend/database.py` / `/users` | `mansi.bagora@matthey.com`, `arghya.singhroy@matthey.com` | Change temporary passwords on first login; manage users at `/users` |

---

## 🔍 Detailed Step-by-Step Checklist

### 1. GitHub CI/CD Connection (in `backend/.env`)

Open `backend/.env` on the client machine:

#### A. Set `GITHUB_REPO`
* **Default:** `GITHUB_REPO=` (empty)
* **What to set:** The client's GitHub repository where their Ansible playbooks and workflow files reside.
* **Format:** `org-name/repo-name` or `username/repo-name`  
  *(Example: `acme-corp/sap-ansible-automation`)*

#### B. Set GitHub App Credentials (`GITHUB_APP_ID`, `GITHUB_INSTALLATION_ID`, `GITHUB_PRIVATE_KEY_PATH`)
* **Default:** Empty (runs in safe simulation mode)
* **What to set:** Credentials from a GitHub App installed on your target repository (the portal automatically generates RS256 JWTs and installation access tokens).
* **How to create:**
  1. In GitHub, go to **Settings** ➔ **Developer settings** ➔ **GitHub Apps** ➔ **New GitHub App**.
  2. Grant **Repository permissions**: **Actions** (`Read and write`), **Contents** (`Read-only`), **Metadata** (`Read-only`).
  3. Generate a `.pem` private key, note the **App ID**, install the App on your repository, and note the **Installation ID** from the URL.
  4. Configure `backend/.env`:
     ```env
     GITHUB_APP_ID=123456
     GITHUB_INSTALLATION_ID=87654321
     GITHUB_PRIVATE_KEY_PATH=github-app.private-key.pem
     GITHUB_ALLOWED_WORKFLOW=hana_start.yml
     ```
* **Simulation Mode Note:** If GitHub App credentials are left empty (or `FORCE_MOCK_MODE=true`), the portal runs in **safe simulation mode** (ideal for offline demos or dry runs).

#### C. Match Workflow Filenames & Branch (in `backend/automations.json`)
Open `backend/automations.json` and verify:
1. **Workflow Filenames:** The `workflow_file` value for each automation must match the exact YAML filename inside `.github/workflows/` in the client's repository:
   - `hana_start.yml` / `hana_stop.yml`
   - `sap_start_linux.yml` / `sap_stop_linux.yml`
   - `sap_start_windows.yml` / `sap_stop_windows.yml`
   - `oracle_start_linux.yml` / `oracle_stop_linux.yml`
   - `oracle_start_windows.yml` / `oracle_stop_windows.yml`
2. **Git Branch:** Each automation has `"git_ref": "main"`. If the client repository's default branch is `master` or `production`, update `"git_ref"` accordingly.

---

### 2. Network Ports, CORS & Firewall

#### A. Backend Port (`PORTAL_PORT`)
* **Default:** `PORTAL_PORT=8000` (in `backend/.env`).
* **Check:** Ensure port `8000` is free. If occupied, set another port (e.g. `PORTAL_PORT=8080`).
* **Important:** If you change the backend port, also update `frontend/vite.config.ts`:
  ```ts
  proxy: {
    '/api': {
      target: 'http://127.0.0.1:8080',  // Match your new port
      changeOrigin: true,
    },
    ...
  }
  ```

#### B. CORS Allowed Origins (`CORS_ORIGINS`)
* **Default:** `CORS_ORIGINS=http://localhost:5173,http://localhost:5174,http://localhost:3000`
* **When to update:** If users access the portal over the company network via an IP address or internal domain, add the client's URL:
  ```env
  CORS_ORIGINS=http://localhost:5173,http://192.168.1.50:5173,http://automation.client-corp.internal
  ```

#### C. Outbound Firewall Rule
* The host running the backend requires **outbound HTTPS access on port 443** to `https://api.github.com` so HTTPX can call GitHub Actions APIs.

---

### 3. Application Security & Credentials

#### A. Change `PORTAL_SECRET_KEY`
* **Default:** `portal-dev-secret-key-change-in-production`
* **Update to:** A secure random secret string:
  ```bash
  # Generate on Linux/macOS:
  openssl rand -hex 32
  ```
  Paste the output into `backend/.env`:
  ```env
  PORTAL_SECRET_KEY=9f83b2a7c41e8d05267bf0134a98e21f...
  ```

#### B. Designated Approver Identity
* **Default:** `DESIGNATED_APPROVER=approver_user`
* **Purpose:** Only this username (or a user with role `approver` or `admin`) can approve requests.

#### C. Initial Admin Accounts, Authentication & User Management
* **Authentication:** All dashboard, catalogue, request, approval, execution, and user management routes require an authenticated Bearer session (`POST /api/v1/auth/login`). Passwords are stored as salted `PBKDF2-HMAC-SHA256` hashes (600,000 iterations).
* **Initial High-Privilege Admin Accounts:**
  - `mansi.bagora@matthey.com` (`role: admin`, forced password change on first login)
  - `arghya.singhroy@matthey.com` (`role: admin`, forced password change on first login)
  - Temporary passwords are distributed out-of-band and are **never** stored in plaintext. Both administrators must change their temporary password upon first login before accessing the dashboard.
* **Password Management & Logout:**
  - Users can change their password at any time via **Change Password** in the left sidebar (`POST /api/v1/auth/change-password`).
  - Clicking **Sign Out** (`POST /api/v1/auth/logout`) immediately revokes the active session token on the backend.
* **Adding & Managing Users (Admin Only):**
  1. Sign in as an `admin` user and click **Users** in the left sidebar (`/users`).
  2. Click **Add User**, enter the user's **Full Name**, **Email Address**, **Role** (`requester`, `approver`, or `admin`), and a **Temporary Password** (min 8 characters). New users are automatically flagged to change their temporary password on first login.
  3. To update a user's role, disable/re-enable their account, or issue a temporary password reset, click **Edit** next to the user. Resetting a password or disabling an account automatically revokes active sessions for that user.
  4. To remove an account, click **Delete** next to the user (administrators cannot delete or disable their own account).

---

### 4. Adding or Modifying Automation Workflows (Zero Code Changes)

All automations are driven by `backend/automations.json` (or the custom file configured via `CATALOGUE_PATH` in `backend/.env`). Adding, disabling, or modifying a workflow requires **no Python or React code changes**.

1. Open `backend/automations.json` and add a new object inside `"automations"`:
   ```json
   {
     "id": "sap-linux-restart",
     "name": "SAP Restart",
     "category": "SAP",
     "os": "Linux",
     "action": "START",
     "description": "Restart SAP application server instances on Linux hosts.",
     "workflow_file": "sap_restart_linux.yml",
     "git_ref": "main",
     "enabled": true,
     "requires_configuration": false,
     "required_inputs": [
       {
         "name": "sid",
         "label": "System ID (SID)",
         "type": "string",
         "placeholder": "e.g. S4H",
         "regex": "^[A-Za-z0-9]{3}$",
         "description": "3-character SAP System ID"
       }
     ],
     "optional_inputs": [],
     "github_input_mapping": {
       "sid": "sid",
       "action": "action"
     }
   }
   ```
2. Optional per-workflow repository override: add `"github_repo": "other-org/other-repo"` to target a different repository for a specific workflow.
3. No restart is required for the backend to serve updated `automations.json` entries (the catalogue is read dynamically per request).

---

### 5. Pre-Flight Verification Checklist (Smoke Test)

Run these 4 quick commands on the client machine to confirm everything is operational:

```bash
# 1. Check Backend Health
curl -s http://localhost:8000/health
# Expected Output: {"status":"ok","service":"lightweight-automation-portal"}

# 2. Check Catalogue Loading
curl -s http://localhost:8000/api/v1/automations | grep "hana-linux-start"
# Expected: Returns the JSON automation catalogue

# 3. Run Automated Pytest Suite
cd backend
PYTHONPATH=. .venv/bin/pytest tests/test_portal.py -v
# Expected: 11 passed in ~0.20s

# 4. Verify Frontend Production Build
cd ../frontend
npm run build
# Expected: built in ~200ms with 0 errors
```
