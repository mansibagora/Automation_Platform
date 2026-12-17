# Client Deployment & Production Administration Guide

This guide provides end-to-end instructions for deploying, configuring, and operating the **Lightweight Infrastructure Automation Portal** in customer production and on-premise environments.

---

## 1. System Requirements & Architecture Overview

The portal runs directly on the local operating system without requiring Docker, Kubernetes, RabbitMQ, or external database clusters.

### Recommended System Specifications:
- **Operating System:** RHEL 9.4 (or compatible Linux: RHEL 8+, Rocky Linux 8+, Ubuntu 20.04+, Debian 11+), macOS 12+, or Windows Server 2019+
- **CPU:** 2 vCPU minimum
- **RAM:** 2 GB minimum (4 GB recommended)
- **Disk:** 10 GB free space
- **Runtimes:**
  - **Python:** 3.12 (with `venv` and `pip`; on RHEL 9.4 install via `sudo dnf install -y python3.12 python3.12-pip`)
  - **Node.js:** 16.20.2 (with `npm`)

### Network & Firewall Requirements:
- **Inbound:** Port `8000` (Backend API) and Port `5173` (Frontend) or Port `80`/`443` if using Nginx reverse proxy.
- **Outbound:** HTTPS (Port `443`) to `api.github.com` (required only if triggering live GitHub Actions CI/CD workflows).

---

## 2. Source Code Installation

Clone the repository and checkout the standalone lightweight branch:

```bash
git clone https://github.com/mansibagora/Automation_Platform.git
cd Automation_Platform
git checkout standalone-lightweight-portal
```

---

## 3. Backend Deployment

### Step 3.1: Python Virtual Environment & Dependencies
```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Step 3.2: Environment Configuration
Copy the configuration template:
```bash
cp .env.example .env
```

Edit `backend/.env` to configure your environment (see `.env.example` for all supported keys):
```env
# Server Bind Host & Port (Defaults: 0.0.0.0 and 8000)
PORTAL_HOST=0.0.0.0
PORTAL_PORT=8000

# SQLite Database & Catalogue Paths (relative to backend/ or absolute path on RHEL)
PORTAL_DB_PATH=portal.db
CATALOGUE_PATH=automations.json

# GitHub Actions Integration via GitHub App (Leave App credentials blank or set FORCE_MOCK_MODE=true for simulation)
GITHUB_APP_ID=123456
GITHUB_INSTALLATION_ID=87654321
GITHUB_PRIVATE_KEY_PATH=github-app.private-key.pem
GITHUB_ALLOWED_WORKFLOW=hana_start.yml
GITHUB_ORG=your-organization
GITHUB_REPO=your-organization/your-ansible-repo
GITHUB_API_BASE_URL=https://api.github.com
GITHUB_WEB_BASE_URL=https://github.com
GITHUB_DEFAULT_BRANCH=main
GITHUB_BRANCH_OVERRIDE=
GITHUB_TIMEOUT_SECONDS=15.0
GITHUB_SYNC_TIMEOUT_SECONDS=10.0
FORCE_MOCK_MODE=false

# Application Security & Role Defaults
PORTAL_SECRET_KEY=generate_a_secure_random_string_here
DESIGNATED_APPROVER=approver_user
DEFAULT_PORTAL_USER=engineer_user

# Allowed CORS Origins (comma-separated URLs)
CORS_ORIGINS=http://localhost:5173,http://localhost:8000,http://your-server-ip:5173
```

---

## 4. GitHub Actions CI/CD Integration Setup (GitHub App)

If connecting to your real GitHub repository where existing Ansible playbooks reside:

1. **Create & Install a GitHub App:**
   - In GitHub, navigate to **Settings** ➔ **Developer settings** ➔ **GitHub Apps** ➔ **New GitHub App**.
   - Grant **Repository permissions**: **Actions** (`Read and write`), **Contents** (`Read-only`), and **Metadata** (`Read-only`).
   - Generate and download a **Private Key (`.pem`)** and note the **App ID**.
   - Install the App on your target repository and copy the **Installation ID** from the installation URL.
   - *(See `MOCK_TO_REAL_EXECUTION_GUIDE.md` for beginner-friendly, click-by-click instructions.)*
2. **Set GitHub App Credentials & Scoped Workflow in `backend/.env`:**
   ```env
   GITHUB_APP_ID=123456
   GITHUB_INSTALLATION_ID=87654321
   GITHUB_PRIVATE_KEY_PATH=/opt/Automation_Platform/backend/github-app.private-key.pem
   GITHUB_ALLOWED_WORKFLOW=hana_start.yml
   GITHUB_REPO=my-company/ansible-infrastructure
   ```
3. **Verify the Scoped GitHub Workflow Exists:**
   Ensure the single scoped workflow configured in `GITHUB_ALLOWED_WORKFLOW` (default: `hana_start.yml`) exists under `.github/workflows/` in that repository and defines a `workflow_dispatch` trigger.

> **Note on Simulated Mode:** If GitHub App credentials are left empty (or `FORCE_MOCK_MODE=true`), the portal automatically functions in realistic simulation mode, allowing complete validation of the approval lifecycle and log viewing without GitHub credentials.

---

## 5. Frontend Deployment & Production Build

### Step 5.1: Install Dependencies
```bash
cd ../frontend
npm install
```

### Step 5.2: Build Static Production Assets
```bash
npm run build
```
The compiled, production-ready static assets are generated in `frontend/dist/`.

---

## 6. Production Process Management (Recommended Linux Setup)

For enterprise production deployments, configure **systemd** service units to run the backend and frontend automatically on system boot.

### Option A: Systemd Backend Service (`/etc/systemd/system/portal-backend.service`)
```ini
[Unit]
Description=Lightweight Infrastructure Automation Portal - Backend API
After=network.target

[Service]
Type=simple
User=portaluser
WorkingDirectory=/opt/Automation_Platform/backend
Environment="PATH=/opt/Automation_Platform/backend/.venv/bin:/usr/bin"
EnvironmentFile=/opt/Automation_Platform/backend/.env
ExecStart=/opt/Automation_Platform/backend/.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --workers 2
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Enable and start the backend:
```bash
sudo systemctl daemon-reload
sudo systemctl enable portal-backend
sudo systemctl start portal-backend
```

### Option B: Nginx Reverse Proxy with HTTPS (Recommended)
Configure Nginx to serve the frontend static files and proxy `/api` calls to the backend:

```nginx
server {
    listen 80;
    server_name portal.internal.company.com;

    # Serve compiled frontend React SPA
    root /opt/Automation_Platform/frontend/dist;
    index index.html;

    location / {
        try_files $uri $uri/ /index.html;
    }

    # Proxy API and Health endpoints to FastAPI backend
    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /health {
        proxy_pass http://127.0.0.1:8000;
    }
}
```

---

## 7. Database Persistence & Backup

The application persists all requests, executions, and audit records in **`backend/portal.db`** (SQLite).

### Creating an Online Backup:
SQLite supports hot backups without stopping the service:
```bash
sqlite3 /opt/Automation_Platform/backend/portal.db ".backup '/var/backups/portal_$(date +%Y%m%d_%H%M%S).db'"
```

### Automated Daily Cron Job:
Add to `crontab -e`:
```cron
0 2 * * * sqlite3 /opt/Automation_Platform/backend/portal.db ".backup '/var/backups/portal_$(date +\%Y\%m\%d).db'"
```

---

## 8. Verification & Smoke Testing

Run the following checks to confirm operational health:

```bash
# 1. Health Probe
curl -i http://localhost:8000/health
# Expected: HTTP 200 OK {"status":"ok","service":"lightweight-automation-portal"}

# 2. Catalogue API Probe
curl -s http://localhost:8000/api/v1/automations | grep "hana-linux-start"

# 3. Automated Test Suite Run
cd /opt/Automation_Platform/backend
PYTHONPATH=. .venv/bin/pytest tests/test_portal.py -v
```

---

## 9. Security, Authentication & User Management

1. **Never commit `.env` with live GitHub credentials or plaintext passwords.** Keep `.env` strictly local or managed via secret managers (Vault, AWS Secrets Manager, etc.).
2. **Rotate `PORTAL_SECRET_KEY`** before opening the portal to internal networks (this key signs all session tokens).
3. **Initial Admin Onboarding:** Sign in at `/login` as `mansi.bagora@matthey.com` or `arghya.singhroy@matthey.com` using the out-of-band temporary password. The portal enforces an immediate password change at `/change-password` before granting dashboard access.
4. **Role-Based Access Control & User Management:**
   - `requester`: Can view Dashboard & Catalogue, submit requests, and view Executions. Does **not** see or access **Approvals** (`/approvals`, `/api/v1/approvals/pending`) or **Users** (`/users`, `/api/v1/users`).
   - `approver`: All `requester` permissions plus **Approvals** (`/approvals`) to Approve/Reject requests and trigger GitHub Actions dispatch. Does **not** see or access **Users** or role management.
   - `admin`: All `approver` permissions plus full **Users** management (`/users`) to create users, assign roles, reset temporary passwords, and disable/delete accounts.
5. **Use HTTPS:** In enterprise environments, always terminate SSL/TLS via Nginx, Traefik, or an AWS Application Load Balancer.
