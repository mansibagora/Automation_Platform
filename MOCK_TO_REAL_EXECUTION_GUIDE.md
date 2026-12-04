# Mock-to-Real Execution Guide (GitHub.com + GitHub Actions + Ansible)

This guide covers every step to switch the already-running **Automation Platform** from **MOCK** mode to **REAL** execution via **github.com** and **GitHub Actions** (`workflow_dispatch` → Ansible).

- **MOCK mode remains available** as an instant fallback (`FORCE_MOCK_MODE=true` in `backend/.env`).
- **Do not run real `START`/`STOP` automations** until the safe, non-destructive test in Step 7 passes.

---

## Architecture: Mock vs. Real Flow

```text
React UI (Catalogue / RequestModal)
  └─▶ POST /api/v1/requests (status: PENDING_APPROVAL)
        └─▶ Approver clicks Approve (Approvals.tsx)
              └─▶ POST /api/v1/requests/{id}/approve (backend/main.py)
                    └─▶ dispatch_workflow() (backend/github_service.py)
                          ├─ [MOCK] FORCE_MOCK_MODE=true or missing token/repo
                          └─ [REAL] POST https://api.github.com/repos/{owner}/{repo}/actions/workflows/{workflow_file}/dispatches
                                └─▶ GitHub Actions Runner executes Ansible playbook
                                      └─▶ sync_execution_status() polls /actions/runs/{run_id} & /jobs
                                            └─▶ SQLite (portal.db) & React UI (Executions.tsx) updated
```

---

## Step 1: GitHub.com PAT & Workflow Inspection *(You — Browser & Client Linux Terminal)*

### 1.1 Create a GitHub Personal Access Token (PAT)
- **WHERE**: `github.com` (Web Browser)
- **WHICH**: **Profile Icon (top-right) → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**
- **WHAT**:
  - **Resource owner**: User or Organization owning your Ansible repository.
  - **Repository access**: **Only select repositories** → select your Ansible repository.
  - **Repository permissions**:
    - **Actions**: `Read and write` *(required to trigger `workflow_dispatch` and read run/job status)*
    - **Contents**: `Read-only`
    - **Metadata**: `Read-only`
  - *(If using a **Classic PAT** instead: select `repo` and `workflow` scopes.)*
  - *(If your GitHub Organization uses **SAML SSO**: after creating the token, click **Configure SSO → Authorize** next to the token.)*
- **WHY**: The backend authenticates to `https://api.github.com` with `Authorization: Bearer <GITHUB_TOKEN>`.

### 1.2 Inspect Your Existing `.github/workflows/*.yml` Files
- **WHERE**: `github.com` → Your Ansible Repository → `.github/workflows/` (on your target branch, e.g., `main`).
- **WHAT**: Note down for every workflow:
  1. Exact filename (e.g., `hana_start.yml`).
  2. Branch name (e.g., `main`).
  3. Exact `on.workflow_dispatch.inputs` keys.
- **WHY**: GitHub returns **HTTP 422 (`Unexpected inputs provided`)** if the backend sends any input key not declared in `on.workflow_dispatch.inputs`.

### 1.3 Verify Connectivity & Token from Client Linux Server
- **WHERE**: Client Linux Server (Terminal)
- **WHAT**: Run a read-only `curl` test (does **not** trigger any workflow):
  ```bash
  curl -sS -w "\nHTTP_STATUS:%{http_code}\n" \
    -H "Authorization: Bearer YOUR_TOKEN" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/YOUR_OWNER/YOUR_REPO/actions/workflows"
  ```
- **EXPECTED OUTPUT**:
  - `HTTP_STATUS:200`
  - JSON listing `"workflows": [...]` with `"path": ".github/workflows/..."` and `"state": "active"`.
- **VERIFY**: Do not proceed until you get `HTTP_STATUS:200`. (`401` = bad token, `403` = missing `Actions` permission or SSO not authorized, `404` = wrong `OWNER/REPO`).

---

## Step 2: Create a Safe Non-Destructive Test Workflow *(You — GitHub Repository)*

- **WHERE**: Your GitHub Repository → `.github/workflows/connectivity_test.yml` (on your target branch, e.g., `main`).
- **WHY**: Allows testing end-to-end `workflow_dispatch`, run ID capture, status polling, and log sync **without** touching any SAP, HANA, or Oracle host.
- **WHAT**: Add this workflow file to `.github/workflows/connectivity_test.yml`:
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
      runs-on: ubuntu-latest # Or your self-hosted runner label if testing runner connectivity
      steps:
        - name: Echo dispatch inputs
          run: |
            echo "Connectivity test succeeded."
            echo "SID=${{ inputs.sid }}"
            echo "ACTION=${{ inputs.action }}"
            sleep 5
  ```
- **VERIFY**: In GitHub → **Actions** tab, confirm **Portal Connectivity Test** appears in the left sidebar.

---

## Step 3: Backend Code Changes *(Application Source Code on Client Server / Repo)*

Three Python backend files need targeted fixes so real GitHub Actions execution works reliably:
1. `backend/config.py`
2. `backend/github_service.py`
3. `backend/main.py`

### 3.1 `backend/config.py`
- **WHAT**: Add configuration options for run-ID lookup retries and optional portal metadata inputs.
- **WHY**: GitHub's `POST .../dispatches` returns `204 No Content` with no run ID; the backend needs retry settings to fetch the newly created run ID. Also prevents `422` errors when workflows don't declare `request_id`/`dispatched_by`.
- **EXACT CHANGE**: In `class Settings(BaseSettings):`, right after `force_mock_mode: bool = False`, add:
  ```python
      github_run_lookup_attempts: int = 4
      github_run_lookup_delay_seconds: float = 1.5
      github_send_portal_metadata_inputs: bool = False
  ```

### 3.2 `backend/github_service.py`
- **WHAT**:
  1. Only send `inputs` that are mapped in `github_input_mapping` (unless `github_send_portal_metadata_inputs=True`), while still enforcing `action = automation["action"]` and `sid = sid`.
  2. Fix the run ID race condition: record `dispatch_started_at` before `POST .../dispatches`, then retry `GET .../actions/workflows/{workflow_file}/runs?event=workflow_dispatch&branch={git_ref}&per_page=5` and match `created_at >= dispatch_started_at - 10s`.
  3. In `sync_execution_status`:
     - Resolve `target_repo` from `automations.json` (falling back to `settings.resolved_github_repo`).
     - Recover missing `github_run_id` if dispatch returned before GitHub indexed the run.
     - Map `conclusion == "success"` → `COMPLETED` and any other completed conclusion (`failure`, `cancelled`, `timed_out`, `action_required`, `stale`, etc.) → `FAILED`.
     - Fetch `GET /repos/{target_repo}/actions/runs/{run_id}/jobs` and update `executions.log_summary` with real job/step results.
  4. Add `check_github_connectivity()` for safe health verification.
- **EXACT CODE**: Replace the contents of `backend/github_service.py` with:
  ```python
  import asyncio
  import logging
  import uuid
  from datetime import datetime, timedelta, timezone
  from typing import Optional
  import httpx
  from config import settings
  from database import get_db, log_audit
  from schemas import get_automation_by_id, load_catalogue

  logger = logging.getLogger("github_service")


  def _github_headers() -> dict[str, str]:
      return {
          "Authorization": f"Bearer {settings.github_token}",
          "Accept": "application/vnd.github+json",
          "X-GitHub-Api-Version": settings.github_api_version,
      }


  def _parse_gh_timestamp(ts: Optional[str]) -> Optional[datetime]:
      if not ts:
          return None
      try:
          return datetime.fromisoformat(ts.replace("Z", "+00:00"))
      except ValueError:
          return None


  async def _find_dispatched_run(
      client: httpx.AsyncClient,
      target_repo: str,
      workflow_file: str,
      git_ref: str,
      dispatch_started_at: datetime,
      attempts: int = 1,
      delay_seconds: float = 0.0,
  ) -> tuple[Optional[str], Optional[str]]:
      runs_url = (
          f"{settings.resolved_github_api_base}/repos/{target_repo}"
          f"/actions/workflows/{workflow_file}/runs"
      )
      params = {"event": "workflow_dispatch", "branch": git_ref, "per_page": 5}
      cutoff = dispatch_started_at - timedelta(seconds=10)

      for attempt in range(max(1, attempts)):
          if attempt > 0 and delay_seconds > 0:
              await asyncio.sleep(delay_seconds)
          resp = await client.get(runs_url, headers=_github_headers(), params=params)
          if resp.status_code != 200:
              continue
          runs = resp.json().get("workflow_runs", [])
          for run in runs:
              created = _parse_gh_timestamp(run.get("created_at"))
              if created and created >= cutoff:
                  run_id = str(run.get("id"))
                  run_url = run.get("html_url") or (
                      f"{settings.resolved_github_web_base}/{target_repo}/actions/runs/{run_id}"
                  )
                  return run_id, run_url
      return None, None


  async def _fetch_run_log_summary(
      client: httpx.AsyncClient,
      target_repo: str,
      run_id: str,
      gh_status: Optional[str],
      conclusion: Optional[str],
      run_url: Optional[str],
  ) -> str:
      lines = [
          f"GitHub Run ID: {run_id}",
          f"Status: {gh_status or 'unknown'} | Conclusion: {conclusion or 'pending'}",
      ]
      if run_url:
          lines.append(f"URL: {run_url}")

      jobs_url = f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/runs/{run_id}/jobs"
      try:
          jobs_resp = await client.get(jobs_url, headers=_github_headers())
          if jobs_resp.status_code == 200:
              jobs = jobs_resp.json().get("jobs", [])
              if jobs:
                  lines.append("--- Jobs ---")
                  for job in jobs:
                      j_name = job.get("name", "job")
                      j_status = job.get("status", "unknown")
                      j_concl = job.get("conclusion") or "pending"
                      lines.append(f"- {j_name}: {j_status} ({j_concl})")
                      for step in job.get("steps", []):
                          if step.get("conclusion") not in (None, "success", "skipped"):
                              lines.append(
                                  f"  * Step '{step.get('name')}' -> {step.get('conclusion')}"
                              )
      except Exception as exc:
          lines.append(f"(Could not fetch job details: {exc})")

      return "\n".join(lines)


  async def check_github_connectivity() -> dict:
      """Safe, read-only check of GitHub token, repository access, and workflow existence."""
      target_repo = settings.resolved_github_repo
      if settings.force_mock_mode or not settings.github_token or not target_repo:
          return {
              "mode": "MOCK",
              "token_configured": bool(settings.github_token),
              "repo": target_repo,
              "repo_accessible": False,
              "workflows_verified": False,
              "missing_workflows": [],
              "message": "Running in MOCK mode (FORCE_MOCK_MODE=true or missing GITHUB_TOKEN/GITHUB_REPO).",
          }

      repo_url = f"{settings.resolved_github_api_base}/repos/{target_repo}"
      wf_url = f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/workflows?per_page=100"
      try:
          async with httpx.AsyncClient(timeout=settings.github_timeout_seconds) as client:
              repo_resp = await client.get(repo_url, headers=_github_headers())
              if repo_resp.status_code != 200:
                  return {
                      "mode": "REAL",
                      "token_configured": True,
                      "repo": target_repo,
                      "repo_accessible": False,
                      "workflows_verified": False,
                      "missing_workflows": [],
                      "error": f"GitHub repo check returned {repo_resp.status_code}: {repo_resp.text}",
                  }

              wf_resp = await client.get(wf_url, headers=_github_headers())
              if wf_resp.status_code != 200:
                  return {
                      "mode": "REAL",
                      "token_configured": True,
                      "repo": target_repo,
                      "repo_accessible": True,
                      "workflows_verified": False,
                      "missing_workflows": [],
                      "error": f"GitHub workflows check returned {wf_resp.status_code}: {wf_resp.text}",
                  }

              gh_workflows = {
                  wf.get("path", "").split("/")[-1]: wf.get("state")
                  for wf in wf_resp.json().get("workflows", [])
              }
              catalogue = load_catalogue()
              missing = [
                  item["workflow_file"]
                  for item in catalogue
                  if item.get("enabled", True) and item["workflow_file"] not in gh_workflows
              ]
              return {
                  "mode": "REAL",
                  "token_configured": True,
                  "repo": target_repo,
                  "repo_accessible": True,
                  "workflows_verified": len(missing) == 0,
                  "github_workflows_count": len(gh_workflows),
                  "missing_workflows": missing,
              }
      except Exception as exc:
          return {
              "mode": "REAL",
              "token_configured": True,
              "repo": target_repo,
              "repo_accessible": False,
              "workflows_verified": False,
              "missing_workflows": [],
              "error": str(exc),
          }


  async def dispatch_workflow(
      request_id: str,
      automation: dict,
      sid: str,
      parameters: dict,
      operator: str,
  ) -> dict:
      """
      Triggers GitHub Actions workflow via workflow_dispatch with fixed action and mapped parameters.
      """
      exec_id = f"exec-{uuid.uuid4().hex[:8]}"
      workflow_file = automation["workflow_file"]
      git_ref = settings.github_branch_override or automation.get("git_ref") or settings.github_default_branch
      target_repo = automation.get("github_repo") or settings.resolved_github_repo
      fixed_action = automation["action"]

      inputs: dict[str, str] = {}
      mapping = automation.get("github_input_mapping", {})
      if mapping:
          for param_key, mapped_name in mapping.items():
              if param_key == "action":
                  inputs[mapped_name] = fixed_action
              elif param_key == "sid":
                  inputs[mapped_name] = sid
              elif param_key == "request_id":
                  inputs[mapped_name] = request_id
              elif param_key == "dispatched_by":
                  inputs[mapped_name] = operator
              elif param_key in parameters and parameters[param_key] is not None and str(parameters[param_key]).strip():
                  inputs[mapped_name] = str(parameters[param_key])
      else:
          inputs["sid"] = sid
          inputs["action"] = fixed_action

      if settings.github_send_portal_metadata_inputs:
          inputs.setdefault("request_id", request_id)
          inputs.setdefault("dispatched_by", operator)

      now_dt = datetime.now(timezone.utc)
      now_iso = now_dt.isoformat()

      # Fallback MOCK mode
      if settings.force_mock_mode or not settings.github_token or not target_repo:
          log_msg = f"[MOCK DISPATCH] Simulated dispatch for {workflow_file} with inputs: {inputs}"
          logger.info(log_msg)

          simulated_run_id = f"mock-run-{uuid.uuid4().hex[:6]}"
          simulated_run_url = f"https://github.com/mock-org/mock-repo/actions/runs/{simulated_run_id}"

          conn = get_db()
          cursor = conn.cursor()
          cursor.execute(
              """INSERT INTO executions (id, request_id, automation_id, workflow_file, git_ref, status, github_run_id, github_run_url, dispatched_at, log_summary)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
              (exec_id, request_id, automation["id"], workflow_file, git_ref, "QUEUED", simulated_run_id, simulated_run_url, now_iso, log_msg),
          )
          conn.commit()
          conn.close()

          log_audit(request_id, operator, "GITHUB_WORKFLOW_DISPATCHED", f"Simulated run {simulated_run_id}")
          return {
              "execution_id": exec_id,
              "status": "QUEUED",
              "github_run_id": simulated_run_id,
              "github_run_url": simulated_run_url,
              "error": None,
          }

      # Real GitHub API Call
      url = f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/workflows/{workflow_file}/dispatches"
      body = {"ref": git_ref, "inputs": inputs}

      try:
          async with httpx.AsyncClient(timeout=settings.github_timeout_seconds) as client:
              dispatch_started_at = datetime.now(timezone.utc)
              resp = await client.post(url, json=body, headers=_github_headers())

              if resp.status_code == 204:
                  run_id, run_url = await _find_dispatched_run(
                      client=client,
                      target_repo=target_repo,
                      workflow_file=workflow_file,
                      git_ref=git_ref,
                      dispatch_started_at=dispatch_started_at,
                      attempts=settings.github_run_lookup_attempts,
                      delay_seconds=settings.github_run_lookup_delay_seconds,
                  )

                  log_summary = (
                      f"Workflow '{workflow_file}' dispatched to {target_repo}@{git_ref}.\n"
                      f"Inputs: {inputs}\n"
                      f"GitHub Run ID: {run_id or 'Pending indexing (will resolve on next sync)'}"
                  )

                  conn = get_db()
                  cursor = conn.cursor()
                  cursor.execute(
                      """INSERT INTO executions (id, request_id, automation_id, workflow_file, git_ref, status, github_run_id, github_run_url, dispatched_at, log_summary)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (exec_id, request_id, automation["id"], workflow_file, git_ref, "QUEUED", run_id, run_url, now_iso, log_summary),
                  )
                  conn.commit()
                  conn.close()

                  log_audit(request_id, operator, "GITHUB_WORKFLOW_DISPATCHED", f"Workflow {workflow_file} dispatched. Run: {run_id or 'pending'}")
                  return {
                      "execution_id": exec_id,
                      "status": "QUEUED",
                      "github_run_id": run_id,
                      "github_run_url": run_url,
                      "error": None,
                  }

              error_msg = f"GitHub API error {resp.status_code}: {resp.text}"
              logger.error(error_msg)

              conn = get_db()
              cursor = conn.cursor()
              cursor.execute(
                  """INSERT INTO executions (id, request_id, automation_id, workflow_file, git_ref, status, github_run_id, github_run_url, dispatched_at, log_summary)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                  (exec_id, request_id, automation["id"], workflow_file, git_ref, "FAILED", None, None, now_iso, error_msg),
              )
              conn.commit()
              conn.close()

              log_audit(request_id, operator, "GITHUB_DISPATCH_FAILED", error_msg)
              return {
                  "execution_id": exec_id,
                  "status": "FAILED",
                  "github_run_id": None,
                  "github_run_url": None,
                  "error": error_msg,
              }

      except Exception as e:
          err = f"Exception connecting to GitHub: {str(e)}"
          logger.error(err)
          conn = get_db()
          cursor = conn.cursor()
          cursor.execute(
              """INSERT INTO executions (id, request_id, automation_id, workflow_file, git_ref, status, github_run_id, github_run_url, dispatched_at, log_summary)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
              (exec_id, request_id, automation["id"], workflow_file, git_ref, "FAILED", None, None, now_iso, err),
          )
          conn.commit()
          conn.close()

          log_audit(request_id, operator, "GITHUB_DISPATCH_EXCEPTION", err)
          return {
              "execution_id": exec_id,
              "status": "FAILED",
              "github_run_id": None,
              "github_run_url": None,
              "error": err,
          }


  async def sync_execution_status(execution_id: str, operator: str) -> dict:
      """Syncs execution status and job summary with GitHub Actions Run API."""
      conn = get_db()
      cursor = conn.cursor()
      cursor.execute("SELECT * FROM executions WHERE id = ?", (execution_id,))
      row = cursor.fetchone()
      if not row:
          conn.close()
          return {"error": "Execution not found"}

      req_id = row["request_id"]
      curr_status = row["status"]
      run_id = row["github_run_id"]
      run_url = row["github_run_url"]
      auto = get_automation_by_id(row["automation_id"])
      target_repo = (auto.get("github_repo") if auto else None) or settings.resolved_github_repo

      # Mock run handling
      if settings.force_mock_mode or not settings.github_token or not target_repo or (run_id and "mock" in run_id):
          new_status = "COMPLETED" if curr_status == "RUNNING" else "RUNNING"
          now_iso = datetime.now(timezone.utc).isoformat()
          cursor.execute(
              "UPDATE executions SET status = ?, completed_at = ? WHERE id = ?",
              (new_status, now_iso if new_status == "COMPLETED" else None, execution_id),
          )
          cursor.execute("UPDATE automation_requests SET status = ? WHERE id = ?", (new_status, req_id))
          conn.commit()
          conn.close()
          log_audit(req_id, operator, "EXECUTION_STATUS_SYNCED", f"Mock updated to {new_status}")
          return {"status": new_status, "github_run_id": run_id}

      try:
          async with httpx.AsyncClient(timeout=settings.github_sync_timeout_seconds) as client:
              if not run_id:
                  dispatched_dt = _parse_gh_timestamp(row["dispatched_at"]) or datetime.now(timezone.utc)
                  run_id, resolved_url = await _find_dispatched_run(
                      client=client,
                      target_repo=target_repo,
                      workflow_file=row["workflow_file"],
                      git_ref=row["git_ref"],
                      dispatch_started_at=dispatched_dt,
                      attempts=1,
                  )
                  if not run_id:
                      conn.close()
                      return {"status": curr_status, "message": "GitHub Run ID still indexing; retry shortly"}
                  run_url = resolved_url or run_url
                  cursor.execute(
                      "UPDATE executions SET github_run_id = ?, github_run_url = ? WHERE id = ?",
                      (run_id, run_url, execution_id),
                  )

              url = f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/runs/{run_id}"
              resp = await client.get(url, headers=_github_headers())
              if resp.status_code != 200:
                  conn.close()
                  return {"status": curr_status, "error": f"GitHub returned {resp.status_code}"}

              data = resp.json()
              gh_status = data.get("status")
              conclusion = data.get("conclusion")
              run_url = data.get("html_url") or run_url

              if gh_status == "queued":
                  new_status = "QUEUED"
              elif gh_status == "in_progress":
                  new_status = "RUNNING"
              elif gh_status == "completed":
                  new_status = "COMPLETED" if conclusion == "success" else "FAILED"
              else:
                  new_status = "RUNNING"

              log_summary = await _fetch_run_log_summary(
                  client=client,
                  target_repo=target_repo,
                  run_id=run_id,
                  gh_status=gh_status,
                  conclusion=conclusion,
                  run_url=run_url,
              )

              now_iso = datetime.now(timezone.utc).isoformat()
              cursor.execute(
                  """UPDATE executions
                     SET status = ?, github_run_url = ?, completed_at = ?, log_summary = ?
                     WHERE id = ?""",
                  (new_status, run_url, now_iso if new_status in ("COMPLETED", "FAILED") else None, log_summary, execution_id),
              )
              cursor.execute("UPDATE automation_requests SET status = ? WHERE id = ?", (new_status, req_id))
              conn.commit()
              conn.close()

              log_audit(req_id, operator, "EXECUTION_STATUS_SYNCED", f"Status updated to {new_status} (GitHub: {gh_status}/{conclusion})")
              return {"status": new_status, "github_run_id": run_id, "conclusion": conclusion}
      except Exception as e:
          conn.close()
          return {"status": curr_status, "error": str(e)}
  ```

### 3.3 `backend/main.py`
- **WHAT**: Import `check_github_connectivity` and add `GET /api/v1/github/health`.
- **EXACT CHANGE**:
  1. Line 25 — update import:
     ```python
     from github_service import dispatch_workflow, sync_execution_status, check_github_connectivity
     ```
  2. Right after `def health():` (around line 61), add:
     ```python
     @app.get("/api/v1/github/health")
     async def github_health(admin: UserOut = Depends(require_admin)):
         return await check_github_connectivity()
     ```

### 3.4 Validate Backend Changes
- **COMMAND** (in `backend/` with venv active):
  ```bash
  pytest -v
  ```
- **EXPECTED OUTPUT**: All existing tests pass (`10 passed` or more).

---

## Step 4: Align `backend/automations.json` *(Application Config)*

- **WHERE**: `backend/automations.json`
- **WHAT**:
  1. For each of your real automations, verify `workflow_file`, `git_ref`, and `github_input_mapping` match the exact `.github/workflows/*.yml` filename, branch, and `on.workflow_dispatch.inputs` keys from Step 1.2.
  2. Temporarily add this safe test entry inside `"automations": [...]` for Step 7 validation:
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
- **VERIFY**: Ensure valid JSON (`python3 -m json.tool backend/automations.json > /dev/null`).

---

## Step 5: Frontend Auto-Polling *(React UI — `frontend/src/pages/Executions.tsx`)*

- **WHERE**: `frontend/src/pages/Executions.tsx`
- **WHY**: Without auto-polling, execution status stays `QUEUED`/`RUNNING` until a user manually clicks **Sync**.
- **WHAT**: Add an auto-sync `useEffect` right after the existing `useEffect(() => { fetchExecutions(); }, []);` (around line 26):
  ```tsx
  useEffect(() => {
    const activeExecs = executions.filter(
      (e) => e.status === 'QUEUED' || e.status === 'RUNNING'
    );
    if (activeExecs.length === 0) return;

    const timer = setInterval(async () => {
      await Promise.allSettled(
        activeExecs.map((e) => api.post(`/api/v1/executions/${e.id}/sync`))
      );
      fetchExecutions();
    }, 10000);

    return () => clearInterval(timer);
  }, [executions]);
  ```
- **BUILD FRONTEND** (if serving built static files via Nginx on your client server):
  ```bash
  cd frontend && npm run build
  ```

---

## Step 6: Configure `backend/.env` & Restart Backend *(You — Client Linux Server)*

- **WHERE**: `backend/.env` on your client Linux server
- **WHAT**: Update (or add) these values:
  ```env
  GITHUB_TOKEN=github_pat_your_actual_token_here
  GITHUB_ORG=your-github-owner-or-org
  GITHUB_REPO=your-ansible-repo-name
  GITHUB_API_BASE_URL=https://api.github.com
  GITHUB_WEB_BASE_URL=https://github.com
  GITHUB_DEFAULT_BRANCH=main
  FORCE_MOCK_MODE=false
  ```
  *(Note: Never commit `backend/.env` to Git.)*
- **RESTART BACKEND** (use whichever process manager your client server uses, e.g., `systemd`):
  ```bash
  sudo systemctl restart automation-portal-backend
  ```
- **VERIFY**: Call `/api/v1/github/health` using an admin session token (or open it in browser/Postman):
  - Expected JSON:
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
  - If `missing_workflows` is non-empty, fix the `workflow_file` names in `backend/automations.json` before continuing.

---

## Step 7: Safe End-to-End Non-Destructive Validation *(You — Portal UI)*

1. Log in as a **requester** (or admin) → go to **Catalogue** → select **Connectivity Test (Safe)** → enter `SID = TST` → **Submit Request**.
2. Log in as an **approver** (or admin) → go to **Approvals** → **Approve** the request.
3. Go to **Executions**:
   - Confirm **GitHub Run** column shows a real numeric `Run #<id>` linking to `https://github.com/<owner>/<repo>/actions/runs/<id>`.
   - Wait 10–20 seconds without clicking anything: confirm status transitions automatically from `QUEUED` → `RUNNING` → `COMPLETED`.
   - Click **Logs**: confirm it shows real GitHub Run ID, status, conclusion (`success`), and job name (`verify-dispatch`).
   - Refresh the page: confirm the `COMPLETED` status and run link persist from `portal.db`.

---

## Step 8: Enable Real SAP / HANA / Oracle Runs & Rollback Plan

1. **Clean up test entry**: Once Step 7 passes, set `"enabled": false` (or remove the `connectivity-test` block) in `backend/automations.json` and remove `.github/workflows/connectivity_test.yml` if desired.
2. **First real run**: Test one controlled non-production `SID` with explicit approver sign-off, and verify the Ansible job output in GitHub Actions and the portal **Logs** modal.
3. **Instant Rollback to MOCK Mode** (if ever needed):
   - Set `FORCE_MOCK_MODE=true` in `backend/.env` and restart the backend service.
