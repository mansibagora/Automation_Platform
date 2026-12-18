import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
import httpx
import jwt
from config import settings
from database import get_db, log_audit
from schemas import get_automation_by_id, load_catalogue

logger = logging.getLogger("github_service")

_installation_token_cache: dict = {
    "token": None,
    "expires_at": None,
    "cache_key": None,
}
_token_lock = asyncio.Lock()


def clear_github_token_cache() -> None:
    """Clear the cached GitHub App installation access token."""
    _installation_token_cache["token"] = None
    _installation_token_cache["expires_at"] = None
    _installation_token_cache["cache_key"] = None


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": settings.github_api_version,
    }


def _generate_app_jwt() -> str:
    """Generate a short-lived RS256 JWT for GitHub App authentication."""
    app_id = (settings.github_app_id or "").strip()
    private_key = settings.resolved_github_private_key
    if not app_id or not private_key:
        raise RuntimeError(
            "GitHub App credentials are incomplete: GITHUB_APP_ID and a private key are required."
        )

    now = int(datetime.now(timezone.utc).timestamp())
    payload = {
        "iat": now - 60,
        "exp": now + 540,
        "iss": app_id,
    }
    return jwt.encode(payload, private_key, algorithm="RS256")


async def _get_installation_access_token(client: httpx.AsyncClient) -> str:
    """Return a cached or freshly exchanged GitHub App installation access token."""
    installation_id = (settings.github_installation_id or "").strip()
    if not installation_id:
        raise RuntimeError("GITHUB_INSTALLATION_ID is not configured.")

    cache_key = (
        f"{settings.resolved_github_api_base}|"
        f"{(settings.github_app_id or '').strip()}|"
        f"{installation_id}"
    )

    now = datetime.now(timezone.utc)
    cached_token = _installation_token_cache.get("token")
    cached_exp = _installation_token_cache.get("expires_at")
    if (
        cached_token
        and _installation_token_cache.get("cache_key") == cache_key
        and cached_exp
        and cached_exp > now + timedelta(seconds=60)
    ):
        return cached_token

    async with _token_lock:
        # Re-check after acquiring lock in case another coroutine refreshed it
        now = datetime.now(timezone.utc)
        cached_token = _installation_token_cache.get("token")
        cached_exp = _installation_token_cache.get("expires_at")
        if (
            cached_token
            and _installation_token_cache.get("cache_key") == cache_key
            and cached_exp
            and cached_exp > now + timedelta(seconds=60)
        ):
            return cached_token

        app_jwt = _generate_app_jwt()
        token_url = (
            f"{settings.resolved_github_api_base}/app/installations/"
            f"{installation_id}/access_tokens"
        )
        headers = {
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": settings.github_api_version,
        }
        resp = await client.post(token_url, headers=headers)
        if resp.status_code not in (200, 201):
            raise RuntimeError(
                f"GitHub App token exchange failed ({resp.status_code}): {resp.text}"
            )

        data = resp.json()
        token = data.get("token")
        if not token:
            raise RuntimeError("GitHub App token exchange response missing 'token'.")

        expires_at = _parse_gh_timestamp(data.get("expires_at")) or (
            datetime.now(timezone.utc) + timedelta(minutes=55)
        )
        _installation_token_cache["token"] = token
        _installation_token_cache["expires_at"] = expires_at
        _installation_token_cache["cache_key"] = cache_key
        return token


def _parse_gh_timestamp(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


async def _find_dispatched_run(
    client: httpx.AsyncClient,
    token: str,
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
        resp = await client.get(runs_url, headers=_github_headers(token), params=params)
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


_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_MAX_JOB_LOG_CHARS = 60000


def _clean_job_log(raw_log: str, max_chars: int = _MAX_JOB_LOG_CHARS) -> str:
    """Strip BOM/ANSI escape codes, normalize newlines, and cap log size."""
    cleaned = raw_log.lstrip("\ufeff").replace("\r\n", "\n")
    cleaned = _ANSI_ESCAPE_RE.sub("", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = "[... earlier log lines truncated ...]\n" + cleaned[-max_chars:]
    return cleaned


async def _fetch_job_logs(
    client: httpx.AsyncClient,
    token: str,
    target_repo: str,
    job_id: int | str,
) -> tuple[Optional[str], Optional[str]]:
    """Fetch plain-text step-by-step logs for a single GitHub Actions job."""
    job_logs_url = (
        f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/jobs/{job_id}/logs"
    )
    try:
        resp = await client.get(
            job_logs_url,
            headers=_github_headers(token),
            follow_redirects=True,
        )
        if resp.status_code == 200:
            return _clean_job_log(resp.text), None
        return None, f"HTTP {resp.status_code}"
    except Exception as exc:
        return None, str(exc)


async def _fetch_run_log_summary(
    client: httpx.AsyncClient,
    token: str,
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
        jobs_resp = await client.get(jobs_url, headers=_github_headers(token))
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
                        step_num = step.get("number")
                        step_prefix = f"Step {step_num}: " if step_num is not None else "Step "
                        step_state = step.get("conclusion") or step.get("status") or "pending"
                        lines.append(
                            f"  * {step_prefix}'{step.get('name')}' -> {step_state}"
                        )

                for job in jobs:
                    job_id = job.get("id")
                    if job_id is None:
                        continue
                    j_name = job.get("name", "job")
                    j_status = job.get("status", "unknown")
                    job_log, err = await _fetch_job_logs(client, token, target_repo, job_id)
                    if job_log:
                        lines.append(f"\n--- Step Logs: {j_name} ---")
                        lines.append(job_log)
                    elif err == "HTTP 404" and j_status in ("queued", "in_progress"):
                        lines.append(
                            f"\n--- Step Logs: {j_name} ---\n(Step logs will be available once the job completes.)"
                        )
                    elif err:
                        lines.append(
                            f"\n--- Step Logs: {j_name} ---\n(Could not fetch step logs: {err})"
                        )
    except Exception as exc:
        lines.append(f"(Could not fetch job details: {exc})")

    return "\n".join(lines)


async def check_github_connectivity() -> dict:
    """Safe, read-only check of GitHub App auth, repository access, and scoped workflow existence."""
    target_repo = settings.resolved_github_repo
    allowed_wf = settings.resolved_allowed_workflow
    if settings.force_mock_mode or not settings.github_app_configured or not target_repo:
        return {
            "mode": "MOCK",
            "github_app_configured": settings.github_app_configured,
            "app_id_configured": bool((settings.github_app_id or "").strip()),
            "installation_id_configured": bool((settings.github_installation_id or "").strip()),
            "private_key_configured": bool(settings.resolved_github_private_key),
            "repo": target_repo,
            "allowed_workflow": allowed_wf,
            "repo_accessible": False,
            "workflows_verified": False,
            "missing_workflows": [],
            "message": "Running in MOCK mode (FORCE_MOCK_MODE=true or missing GitHub App credentials / GITHUB_REPO).",
        }

    repo_url = f"{settings.resolved_github_api_base}/repos/{target_repo}"
    wf_url = f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/workflows?per_page=100"
    try:
        async with httpx.AsyncClient(timeout=settings.github_timeout_seconds) as client:
            token = await _get_installation_access_token(client)

            repo_resp = await client.get(repo_url, headers=_github_headers(token))
            if repo_resp.status_code != 200:
                return {
                    "mode": "REAL",
                    "github_app_configured": True,
                    "token_acquired": True,
                    "repo": target_repo,
                    "allowed_workflow": allowed_wf,
                    "repo_accessible": False,
                    "workflows_verified": False,
                    "missing_workflows": [],
                    "error": f"GitHub repo check returned {repo_resp.status_code}: {repo_resp.text}",
                }

            wf_resp = await client.get(wf_url, headers=_github_headers(token))
            if wf_resp.status_code != 200:
                return {
                    "mode": "REAL",
                    "github_app_configured": True,
                    "token_acquired": True,
                    "repo": target_repo,
                    "allowed_workflow": allowed_wf,
                    "repo_accessible": True,
                    "workflows_verified": False,
                    "missing_workflows": [],
                    "error": f"GitHub workflows check returned {wf_resp.status_code}: {wf_resp.text}",
                }

            gh_workflows = {
                wf.get("path", "").split("/")[-1]: wf.get("state")
                for wf in wf_resp.json().get("workflows", [])
            }
            if allowed_wf:
                missing = [] if allowed_wf in gh_workflows else [allowed_wf]
            else:
                catalogue = load_catalogue()
                missing = [
                    item["workflow_file"]
                    for item in catalogue
                    if item.get("enabled", True) and item["workflow_file"] not in gh_workflows
                ]
            return {
                "mode": "REAL",
                "github_app_configured": True,
                "token_acquired": True,
                "repo": target_repo,
                "allowed_workflow": allowed_wf,
                "repo_accessible": True,
                "workflows_verified": len(missing) == 0,
                "github_workflows_count": len(gh_workflows),
                "missing_workflows": missing,
            }
    except Exception as exc:
        return {
            "mode": "REAL",
            "github_app_configured": True,
            "token_acquired": False,
            "repo": target_repo,
            "allowed_workflow": allowed_wf,
            "repo_accessible": False,
            "workflows_verified": False,
            "missing_workflows": [],
            "error": str(exc),
        }


def _record_execution(
    exec_id: str,
    request_id: str,
    automation_id: str,
    workflow_file: str,
    git_ref: str,
    status: str,
    github_run_id: Optional[str],
    github_run_url: Optional[str],
    dispatched_at: str,
    log_summary: str,
) -> None:
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO executions (id, request_id, automation_id, workflow_file, git_ref, status, github_run_id, github_run_url, dispatched_at, log_summary)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (exec_id, request_id, automation_id, workflow_file, git_ref, status, github_run_id, github_run_url, dispatched_at, log_summary),
    )
    conn.commit()
    conn.close()


async def dispatch_workflow(
    request_id: str,
    automation: dict,
    sid: str,
    parameters: dict,
    operator: str
) -> dict:
    """
    Triggers GitHub Actions workflow via workflow_dispatch with fixed action and mapped parameters.
    Returns: { "execution_id": str, "status": str, "github_run_id": str | None, "github_run_url": str | None, "error": str | None }
    """
    exec_id = f"exec-{uuid.uuid4().hex[:8]}"
    workflow_file = automation["workflow_file"]
    git_ref = settings.github_branch_override or automation.get("git_ref") or settings.github_default_branch
    target_repo = automation.get("github_repo") or settings.resolved_github_repo
    fixed_action = automation["action"]

    # 1. Prepare exact inputs mapped according to automation definition
    # Strictly enforce fixed action so user input cannot override it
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

    now_iso = datetime.now(timezone.utc).isoformat()

    # 2. Check if GitHub App & repo configured (or forced mock mode)
    if settings.force_mock_mode or not settings.github_app_configured or not target_repo:
        # Graceful development mock mode: Record simulated queued execution with clear trace
        log_msg = f"[MOCK DISPATCH] GitHub App/Repo not configured or FORCE_MOCK_MODE enabled. Simulated dispatch for {workflow_file} with inputs: {inputs}"
        logger.info(log_msg)

        simulated_run_id = f"mock-run-{uuid.uuid4().hex[:6]}"
        simulated_run_url = f"https://github.com/mock-org/mock-repo/actions/runs/{simulated_run_id}"

        _record_execution(
            exec_id, request_id, automation["id"], workflow_file, git_ref,
            "QUEUED", simulated_run_id, simulated_run_url, now_iso, log_msg,
        )
        log_audit(request_id, operator, "GITHUB_WORKFLOW_DISPATCHED", f"Simulated run {simulated_run_id}")
        return {
            "execution_id": exec_id,
            "status": "QUEUED",
            "github_run_id": simulated_run_id,
            "github_run_url": simulated_run_url,
            "error": None
        }

    # 3. Enforce single-workflow scope in REAL mode
    allowed_wf = settings.resolved_allowed_workflow
    if allowed_wf and workflow_file != allowed_wf:
        error_msg = (
            f"Workflow triggering is currently scoped to '{allowed_wf}' only "
            f"(requested '{workflow_file}')."
        )
        logger.warning(error_msg)
        _record_execution(
            exec_id, request_id, automation["id"], workflow_file, git_ref,
            "FAILED", None, None, now_iso, error_msg,
        )
        log_audit(request_id, operator, "GITHUB_DISPATCH_BLOCKED", error_msg)
        return {
            "execution_id": exec_id,
            "status": "FAILED",
            "github_run_id": None,
            "github_run_url": None,
            "error": error_msg,
        }

    # 4. Real GitHub API Call (using GitHub App installation access token)
    url = f"{settings.resolved_github_api_base}/repos/{target_repo}/actions/workflows/{workflow_file}/dispatches"
    body = {
        "ref": git_ref,
        "inputs": inputs,
    }

    try:
        async with httpx.AsyncClient(timeout=settings.github_timeout_seconds) as client:
            token = await _get_installation_access_token(client)
            dispatch_started_at = datetime.now(timezone.utc)
            resp = await client.post(url, json=body, headers=_github_headers(token))

            if resp.status_code == 204:
                # Dispatched successfully. Poll runs list to capture the newly created run ID.
                run_id, run_url = await _find_dispatched_run(
                    client=client,
                    token=token,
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

                _record_execution(
                    exec_id, request_id, automation["id"], workflow_file, git_ref,
                    "QUEUED", run_id, run_url, now_iso, log_summary,
                )
                log_audit(request_id, operator, "GITHUB_WORKFLOW_DISPATCHED", f"Workflow {workflow_file} dispatched. Run: {run_id or 'pending'}")
                return {
                    "execution_id": exec_id,
                    "status": "QUEUED",
                    "github_run_id": run_id,
                    "github_run_url": run_url,
                    "error": None
                }
            else:
                error_msg = f"GitHub API error {resp.status_code}: {resp.text}"
                logger.error(error_msg)
                _record_execution(
                    exec_id, request_id, automation["id"], workflow_file, git_ref,
                    "FAILED", None, None, now_iso, error_msg,
                )
                log_audit(request_id, operator, "GITHUB_DISPATCH_FAILED", error_msg)
                return {
                    "execution_id": exec_id,
                    "status": "FAILED",
                    "github_run_id": None,
                    "github_run_url": None,
                    "error": error_msg
                }

    except Exception as e:
        err = f"Exception connecting to GitHub: {str(e)}"
        logger.error(err)
        _record_execution(
            exec_id, request_id, automation["id"], workflow_file, git_ref,
            "FAILED", None, None, now_iso, err,
        )
        log_audit(request_id, operator, "GITHUB_DISPATCH_EXCEPTION", err)
        return {
            "execution_id": exec_id,
            "status": "FAILED",
            "github_run_id": None,
            "github_run_url": None,
            "error": err
        }


async def sync_execution_status(execution_id: str, operator: str) -> dict:
    """
    Syncs execution status and job summary with GitHub Actions Run API.
    """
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

    # If mock run, transition sensibly for simulation: QUEUED -> RUNNING -> COMPLETED
    if settings.force_mock_mode or not settings.github_app_configured or not target_repo or (run_id and "mock" in run_id):
        new_status = "COMPLETED" if curr_status == "RUNNING" else "RUNNING"
        now_iso = datetime.now(timezone.utc).isoformat()
        cursor.execute(
            "UPDATE executions SET status = ?, completed_at = ? WHERE id = ?",
            (new_status, now_iso if new_status == "COMPLETED" else None, execution_id)
        )
        cursor.execute("UPDATE automation_requests SET status = ? WHERE id = ?", (new_status, req_id))
        conn.commit()
        conn.close()
        log_audit(req_id, operator, "EXECUTION_STATUS_SYNCED", f"Mock updated to {new_status}")
        return {"status": new_status, "github_run_id": run_id}

    try:
        async with httpx.AsyncClient(timeout=settings.github_sync_timeout_seconds) as client:
            token = await _get_installation_access_token(client)
            if not run_id:
                dispatched_dt = _parse_gh_timestamp(row["dispatched_at"]) or datetime.now(timezone.utc)
                run_id, resolved_url = await _find_dispatched_run(
                    client=client,
                    token=token,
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
            resp = await client.get(url, headers=_github_headers(token))
            if resp.status_code == 200:
                data = resp.json()
                gh_status = data.get("status")  # queued, in_progress, completed
                conclusion = data.get("conclusion")  # success, failure, cancelled, etc.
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
                    token=token,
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
                    (new_status, run_url, now_iso if new_status in ("COMPLETED", "FAILED") else None, log_summary, execution_id)
                )
                cursor.execute("UPDATE automation_requests SET status = ? WHERE id = ?", (new_status, req_id))
                conn.commit()
                conn.close()

                log_audit(req_id, operator, "EXECUTION_STATUS_SYNCED", f"Status updated to {new_status} (GitHub: {gh_status}/{conclusion})")
                return {"status": new_status, "github_run_id": run_id, "conclusion": conclusion}
            else:
                conn.close()
                return {"status": curr_status, "error": f"GitHub returned {resp.status_code}"}
    except Exception as e:
        conn.close()
        return {"status": curr_status, "error": str(e)}
