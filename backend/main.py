import logging
import uuid
import re
import json
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Depends, HTTPException, Header, Query
from fastapi.middleware.cors import CORSMiddleware

from config import settings
from database import init_db, get_db, log_audit, hash_password, verify_password
from schemas import (
    load_catalogue, get_automation_by_id,
    UserOut, LoginRequest, TokenResponse,
    ChangePasswordRequest, CreateUserRequest, UpdateUserRequest,
    AutomationItem, CreateRequestPayload, ReviewActionPayload,
    RequestOut, ExecutionOut, DashboardSummary
)
from auth import (
    get_current_user, get_active_user, require_admin,
    create_session_token, revoke_session_token, revoke_user_sessions, extract_bearer_token
)
from github_service import dispatch_workflow, sync_execution_status, check_github_connectivity

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("portal_main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting Lightweight Infrastructure Automation Portal backend...")
    init_db()
    logger.info("SQLite database verified and initialized.")
    yield
    logger.info("Shutting down Infrastructure Automation Portal backend.")


app = FastAPI(
    title="Lightweight Infrastructure Automation Portal",
    version="1.0.0",
    description="Clean, lightweight portal for SAP & Oracle infrastructure automation approval and GitHub dispatch.",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- 1. System Health ---

@app.get("/health")
def health():
    return {"status": "ok", "service": "lightweight-automation-portal"}


@app.get("/api/v1/github/health")
async def github_health(admin: UserOut = Depends(require_admin)):
    return await check_github_connectivity()


# --- 2. Auth & Session Endpoints ---

@app.post("/api/v1/auth/login", response_model=TokenResponse)
def login(req: LoginRequest):
    identifier = (req.email or req.username or "").strip()
    if not identifier or not req.password:
        raise HTTPException(status_code=422, detail="Email and password are required")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        """SELECT username, email, name, role, password_hash, must_change_password, is_active
           FROM users
           WHERE LOWER(email) = LOWER(?) OR LOWER(username) = LOWER(?)""",
        (identifier, identifier),
    )
    row = cursor.fetchone()
    conn.close()

    if not row or not verify_password(req.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if not row["is_active"]:
        raise HTTPException(status_code=403, detail="User account is disabled. Contact an administrator.")

    access_token = create_session_token(row["username"])
    log_audit(None, row["username"], "USER_LOGIN", f"Authenticated via email/password")

    user_out = UserOut(
        username=row["username"],
        email=row["email"],
        name=row["name"],
        role=row["role"],
        must_change_password=bool(row["must_change_password"]),
        is_active=bool(row["is_active"]),
    )
    return TokenResponse(access_token=access_token, user=user_out)


@app.post("/api/v1/auth/logout")
def logout(authorization: Optional[str] = Header(None)):
    token = extract_bearer_token(authorization)
    username = revoke_session_token(token)
    if username:
        log_audit(None, username, "USER_LOGOUT", "Session revoked")
    return {"status": "logged_out"}


@app.post("/api/v1/auth/change-password", response_model=UserOut)
def change_password(payload: ChangePasswordRequest, user: UserOut = Depends(get_current_user)):
    if len(payload.new_password) < 8:
        raise HTTPException(status_code=422, detail="New password must be at least 8 characters long")
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=422, detail="New password must be different from the current password")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT password_hash FROM users WHERE username = ?", (user.username,))
    row = cursor.fetchone()
    if not row or not verify_password(payload.current_password, row["password_hash"]):
        conn.close()
        raise HTTPException(status_code=401, detail="Current password is incorrect")

    new_hash = hash_password(payload.new_password)
    cursor.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE username = ?",
        (new_hash, user.username),
    )
    cursor.execute(
        "SELECT username, email, name, role, must_change_password, is_active FROM users WHERE username = ?",
        (user.username,),
    )
    updated = cursor.fetchone()
    conn.commit()
    conn.close()

    log_audit(None, user.username, "PASSWORD_CHANGED", "User updated password")

    return UserOut(
        username=updated["username"],
        email=updated["email"],
        name=updated["name"],
        role=updated["role"],
        must_change_password=bool(updated["must_change_password"]),
        is_active=bool(updated["is_active"]),
    )


@app.get("/api/v1/auth/me", response_model=UserOut)
def me(user: UserOut = Depends(get_current_user)):
    return user


# --- 2b. Admin User Management ---

@app.get("/api/v1/users", response_model=list[UserOut])
def list_users(admin: UserOut = Depends(require_admin)):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT username, email, name, role, must_change_password, is_active FROM users ORDER BY created_at ASC, username ASC"
    )
    rows = cursor.fetchall()
    conn.close()
    return [
        UserOut(
            username=r["username"],
            email=r["email"],
            name=r["name"],
            role=r["role"],
            must_change_password=bool(r["must_change_password"]),
            is_active=bool(r["is_active"]),
        )
        for r in rows
    ]


@app.post("/api/v1/users", response_model=UserOut)
def create_user(payload: CreateUserRequest, admin: UserOut = Depends(require_admin)):
    email = payload.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=422, detail="A valid email address is required")
    if payload.role not in ("requester", "approver", "admin"):
        raise HTTPException(status_code=422, detail="Role must be one of: requester, approver, admin")
    if len(payload.temporary_password) < 8:
        raise HTTPException(status_code=422, detail="Temporary password must be at least 8 characters long")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT username FROM users WHERE LOWER(email) = ? OR LOWER(username) = ?",
        (email, email),
    )
    if cursor.fetchone():
        conn.close()
        raise HTTPException(status_code=409, detail=f"User '{email}' already exists")

    pw_hash = hash_password(payload.temporary_password)
    now_iso = datetime.now(timezone.utc).isoformat()
    must_change = 1 if payload.must_change_password else 0

    cursor.execute(
        """INSERT INTO users
           (username, email, name, role, password_hash, must_change_password, is_active, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
        (email, email, payload.name.strip(), payload.role, pw_hash, must_change, now_iso),
    )
    conn.commit()
    conn.close()

    log_audit(None, admin.username, "USER_CREATED", f"Created user {email} with role={payload.role}")

    return UserOut(
        username=email,
        email=email,
        name=payload.name.strip(),
        role=payload.role,
        must_change_password=bool(must_change),
        is_active=True,
    )


@app.patch("/api/v1/users/{target_username}", response_model=UserOut)
def update_user(target_username: str, payload: UpdateUserRequest, admin: UserOut = Depends(require_admin)):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT username, email, name, role, must_change_password, is_active FROM users WHERE username = ?",
        (target_username,),
    )
    row = cursor.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="User not found")

    if target_username == admin.username and payload.is_active is False:
        conn.close()
        raise HTTPException(status_code=400, detail="Administrators cannot disable their own account")
    if target_username == admin.username and payload.role and payload.role != "admin":
        conn.close()
        raise HTTPException(status_code=400, detail="Administrators cannot downgrade their own role")

    new_name = payload.name.strip() if payload.name is not None else row["name"]
    new_role = payload.role if payload.role is not None else row["role"]
    if new_role not in ("requester", "approver", "admin"):
        conn.close()
        raise HTTPException(status_code=422, detail="Role must be one of: requester, approver, admin")

    new_active = (1 if payload.is_active else 0) if payload.is_active is not None else row["is_active"]

    if payload.temporary_password is not None:
        if len(payload.temporary_password) < 8:
            conn.close()
            raise HTTPException(status_code=422, detail="Temporary password must be at least 8 characters long")
        new_hash = hash_password(payload.temporary_password)
        cursor.execute(
            """UPDATE users
               SET name = ?, role = ?, is_active = ?, password_hash = ?, must_change_password = 1
               WHERE username = ?""",
            (new_name, new_role, new_active, new_hash, target_username),
        )
        revoke_user_sessions(target_username)
    else:
        cursor.execute(
            "UPDATE users SET name = ?, role = ?, is_active = ? WHERE username = ?",
            (new_name, new_role, new_active, target_username),
        )
        if not new_active:
            revoke_user_sessions(target_username)

    cursor.execute(
        "SELECT username, email, name, role, must_change_password, is_active FROM users WHERE username = ?",
        (target_username,),
    )
    updated = cursor.fetchone()
    conn.commit()
    conn.close()

    log_audit(None, admin.username, "USER_UPDATED", f"Updated user {target_username} (role={new_role}, active={bool(new_active)})")

    return UserOut(
        username=updated["username"],
        email=updated["email"],
        name=updated["name"],
        role=updated["role"],
        must_change_password=bool(updated["must_change_password"]),
        is_active=bool(updated["is_active"]),
    )


@app.delete("/api/v1/users/{target_username}")
def delete_user(target_username: str, admin: UserOut = Depends(require_admin)):
    if target_username == admin.username:
        raise HTTPException(status_code=400, detail="Administrators cannot delete their own account")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT username FROM users WHERE username = ?", (target_username,))
    if not cursor.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="User not found")

    revoke_user_sessions(target_username)
    cursor.execute("DELETE FROM sessions WHERE username = ?", (target_username,))
    cursor.execute("DELETE FROM users WHERE username = ?", (target_username,))
    conn.commit()
    conn.close()

    log_audit(None, admin.username, "USER_DELETED", f"Deleted user {target_username}")
    return {"status": "deleted", "username": target_username}


# --- 3. Automation Catalogue ---

@app.get("/api/v1/automations", response_model=list[AutomationItem])
def list_automations(user: UserOut = Depends(get_active_user)):
    return load_catalogue()


@app.get("/api/v1/automations/{automation_id}", response_model=AutomationItem)
def get_automation(automation_id: str, user: UserOut = Depends(get_active_user)):
    auto = get_automation_by_id(automation_id)
    if not auto:
        raise HTTPException(status_code=404, detail="Automation not found in catalogue")
    return auto


# --- 4. Request Management ---

@app.post("/api/v1/requests", response_model=RequestOut)
def create_request(payload: CreateRequestPayload, user: UserOut = Depends(get_active_user)):
    auto = get_automation_by_id(payload.automation_id)
    if not auto:
        raise HTTPException(status_code=404, detail="Invalid automation ID")

    if not auto.get("enabled", True):
        raise HTTPException(status_code=400, detail="This automation is currently disabled")

    # Validate SID
    sid = payload.sid.strip().upper()
    if not sid:
        raise HTTPException(status_code=422, detail="SID is required")

    # Validate dynamic required inputs
    for req_field in auto.get("required_inputs", []):
        field_name = req_field["name"]
        val = payload.parameters.get(field_name)
        if field_name == "sid":
            val = sid
        if not val or not str(val).strip():
            raise HTTPException(status_code=422, detail=f"Required parameter '{req_field['label']}' is missing")

        regex = req_field.get("regex")
        if regex and not re.match(regex, str(val).strip(), re.IGNORECASE):
            raise HTTPException(status_code=422, detail=f"Parameter '{req_field['label']}' format invalid. Expected: {req_field.get('description', regex)}")

    req_id = f"REQ-{uuid.uuid4().hex[:8].upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()
    params = payload.parameters.copy()
    params["sid"] = sid
    # Enforce fixed action
    params["action"] = auto["action"]

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO automation_requests
           (id, automation_id, automation_name, category, os, action, sid, parameters_json, status, requested_by, requested_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (req_id, auto["id"], auto["name"], auto["category"], auto["os"], auto["action"], sid, json.dumps(params), "PENDING_APPROVAL", user.username, now_iso)
    )
    conn.commit()
    conn.close()

    log_audit(req_id, user.username, "REQUEST_CREATED", f"{auto['name']} for SID={sid}")

    return RequestOut(
        id=req_id,
        automation_id=auto["id"],
        automation_name=auto["name"],
        category=auto["category"],
        os=auto["os"],
        action=auto["action"],
        sid=sid,
        parameters=params,
        status="PENDING_APPROVAL",
        requested_by=user.username,
        requested_at=now_iso,
    )


@app.get("/api/v1/requests", response_model=list[RequestOut])
def list_requests(status: Optional[str] = None, user: UserOut = Depends(get_active_user)):
    conn = get_db()
    cursor = conn.cursor()
    is_reviewer = user.role in ("approver", "admin")
    if status and is_reviewer:
        cursor.execute("SELECT * FROM automation_requests WHERE status = ? ORDER BY requested_at DESC", (status.upper(),))
    elif status:
        cursor.execute(
            "SELECT * FROM automation_requests WHERE status = ? AND requested_by = ? ORDER BY requested_at DESC",
            (status.upper(), user.username),
        )
    elif is_reviewer:
        cursor.execute("SELECT * FROM automation_requests ORDER BY requested_at DESC")
    else:
        cursor.execute(
            "SELECT * FROM automation_requests WHERE requested_by = ? ORDER BY requested_at DESC",
            (user.username,),
        )
    rows = cursor.fetchall()
    conn.close()

    results = []
    for r in rows:
        results.append(RequestOut(
            id=r["id"],
            automation_id=r["automation_id"],
            automation_name=r["automation_name"],
            category=r["category"],
            os=r["os"],
            action=r["action"],
            sid=r["sid"],
            parameters=json.loads(r["parameters_json"]),
            status=r["status"],
            requested_by=r["requested_by"],
            requested_at=r["requested_at"],
            reviewed_by=r["reviewed_by"],
            reviewed_at=r["reviewed_at"],
            review_comment=r["review_comment"],
            execution_id=r["execution_id"],
        ))
    return results


@app.get("/api/v1/approvals/pending", response_model=list[RequestOut])
def list_pending_approvals(user: UserOut = Depends(get_active_user)):
    if user.role not in ("approver", "admin"):
        raise HTTPException(status_code=403, detail="Permission denied: Approver or admin privileges required")
    return list_requests(status="PENDING_APPROVAL", user=user)


# --- 5. Approvals & Rejections ---

@app.post("/api/v1/requests/{request_id}/approve", response_model=RequestOut)
async def approve_request(request_id: str, payload: ReviewActionPayload = ReviewActionPayload(), user: UserOut = Depends(get_active_user)):
    # 1. Role enforcement
    if user.role not in ("approver", "admin"):
        raise HTTPException(status_code=403, detail="Permission denied: Only designated approvers can approve requests")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM automation_requests WHERE id = ?", (request_id,))
    row = cursor.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Request not found")

    if row["status"] != "PENDING_APPROVAL":
        conn.close()
        raise HTTPException(status_code=409, detail=f"Cannot approve request with status '{row['status']}'")

    now_iso = datetime.now(timezone.utc).isoformat()
    auto = get_automation_by_id(row["automation_id"])
    if not auto:
        conn.close()
        raise HTTPException(status_code=400, detail="Automation catalogue definition missing")

    # 2. Update status to APPROVED to prevent duplicate triggers
    cursor.execute(
        """UPDATE automation_requests
           SET status = 'APPROVED', reviewed_by = ?, reviewed_at = ?, review_comment = ?
           WHERE id = ?""",
        (user.username, now_iso, payload.comment, request_id)
    )
    conn.commit()
    conn.close()

    log_audit(request_id, user.username, "REQUEST_APPROVED", payload.comment or "Approved")

    # 3. Trigger GitHub Actions workflow
    params = json.loads(row["parameters_json"])
    dispatch_res = await dispatch_workflow(
        request_id=request_id,
        automation=auto,
        sid=row["sid"],
        parameters=params,
        operator=user.username
    )

    # 4. Link execution and update request status to RUNNING (or FAILED if dispatch rejected)
    final_status = "RUNNING" if dispatch_res["status"] in ("QUEUED", "RUNNING") else "FAILED"

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE automation_requests SET status = ?, execution_id = ? WHERE id = ?",
        (final_status, dispatch_res["execution_id"], request_id)
    )
    cursor.execute("SELECT * FROM automation_requests WHERE id = ?", (request_id,))
    updated_row = cursor.fetchone()
    conn.commit()
    conn.close()

    return RequestOut(
        id=updated_row["id"],
        automation_id=updated_row["automation_id"],
        automation_name=updated_row["automation_name"],
        category=updated_row["category"],
        os=updated_row["os"],
        action=updated_row["action"],
        sid=updated_row["sid"],
        parameters=json.loads(updated_row["parameters_json"]),
        status=updated_row["status"],
        requested_by=updated_row["requested_by"],
        requested_at=updated_row["requested_at"],
        reviewed_by=updated_row["reviewed_by"],
        reviewed_at=updated_row["reviewed_at"],
        review_comment=updated_row["review_comment"],
        execution_id=updated_row["execution_id"],
    )


@app.post("/api/v1/requests/{request_id}/reject", response_model=RequestOut)
def reject_request(request_id: str, payload: ReviewActionPayload = ReviewActionPayload(), user: UserOut = Depends(get_active_user)):
    if user.role not in ("approver", "admin"):
        raise HTTPException(status_code=403, detail="Permission denied: Only designated approvers can reject requests")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM automation_requests WHERE id = ?", (request_id,))
    row = cursor.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Request not found")

    if row["status"] != "PENDING_APPROVAL":
        conn.close()
        raise HTTPException(status_code=409, detail=f"Cannot reject request with status '{row['status']}'")

    now_iso = datetime.now(timezone.utc).isoformat()
    cursor.execute(
        """UPDATE automation_requests
           SET status = 'REJECTED', reviewed_by = ?, reviewed_at = ?, review_comment = ?
           WHERE id = ?""",
        (user.username, now_iso, payload.comment or "Rejected by approver", request_id)
    )
    cursor.execute("SELECT * FROM automation_requests WHERE id = ?", (request_id,))
    updated_row = cursor.fetchone()
    conn.commit()
    conn.close()

    log_audit(request_id, user.username, "REQUEST_REJECTED", payload.comment or "Rejected")

    return RequestOut(
        id=updated_row["id"],
        automation_id=updated_row["automation_id"],
        automation_name=updated_row["automation_name"],
        category=updated_row["category"],
        os=updated_row["os"],
        action=updated_row["action"],
        sid=updated_row["sid"],
        parameters=json.loads(updated_row["parameters_json"]),
        status=updated_row["status"],
        requested_by=updated_row["requested_by"],
        requested_at=updated_row["requested_at"],
        reviewed_by=updated_row["reviewed_by"],
        reviewed_at=updated_row["reviewed_at"],
        review_comment=updated_row["review_comment"],
        execution_id=updated_row["execution_id"],
    )


# --- 6. Execution Monitoring & History ---

@app.get("/api/v1/executions", response_model=list[ExecutionOut])
def list_executions(
    automation_id: Optional[str] = None,
    status: Optional[str] = None,
    user: UserOut = Depends(get_active_user)
):
    conn = get_db()
    cursor = conn.cursor()

    query = """
    SELECT e.*, r.automation_name, r.sid, r.requested_by, r.reviewed_by
    FROM executions e
    JOIN automation_requests r ON e.request_id = r.id
    WHERE 1=1
    """
    params = []
    if automation_id:
        query += " AND e.automation_id = ?"
        params.append(automation_id)
    if status:
        query += " AND e.status = ?"
        params.append(status.upper())

    query += " ORDER BY e.dispatched_at DESC"
    cursor.execute(query, tuple(params))
    rows = cursor.fetchall()
    conn.close()

    results = []
    for r in rows:
        results.append(ExecutionOut(
            id=r["id"],
            request_id=r["request_id"],
            automation_id=r["automation_id"],
            workflow_file=r["workflow_file"],
            git_ref=r["git_ref"],
            status=r["status"],
            github_run_id=r["github_run_id"],
            github_run_url=r["github_run_url"],
            dispatched_at=r["dispatched_at"],
            completed_at=r["completed_at"],
            log_summary=r["log_summary"],
            automation_name=r["automation_name"],
            sid=r["sid"],
            requested_by=r["requested_by"],
            reviewed_by=r["reviewed_by"],
            github_workflow=r["workflow_file"],
            triggered_by=r["reviewed_by"] or r["requested_by"] or "system",
            triggered_at=r["dispatched_at"],
            execution_logs=r["log_summary"]
        ))
    return results


@app.post("/api/v1/executions/{execution_id}/sync")
async def sync_execution(execution_id: str, user: UserOut = Depends(get_active_user)):
    res = await sync_execution_status(execution_id, user.username)
    return res


# --- 7. Dashboard Summary ---

@app.get("/api/v1/dashboard/summary", response_model=DashboardSummary)
def get_dashboard_summary(user: UserOut = Depends(get_active_user)):
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT count(*) FROM automation_requests")
    total_reqs = cursor.fetchone()[0]

    cursor.execute("SELECT count(*) FROM automation_requests WHERE status = 'PENDING_APPROVAL'")
    pending_appr = cursor.fetchone()[0]

    cursor.execute("SELECT count(*) FROM automation_requests WHERE status = 'REJECTED'")
    rejected_reqs = cursor.fetchone()[0]

    cursor.execute("SELECT count(*) FROM executions WHERE status IN ('QUEUED', 'RUNNING')")
    running_execs = cursor.fetchone()[0]

    cursor.execute("SELECT count(*) FROM executions WHERE status = 'COMPLETED'")
    success_execs = cursor.fetchone()[0]

    cursor.execute("SELECT count(*) FROM executions WHERE status = 'FAILED'")
    failed_execs = cursor.fetchone()[0]

    conn.close()

    return DashboardSummary(
        total_requests=total_reqs,
        pending_approvals=pending_appr,
        rejected_requests=rejected_reqs,
        running_executions=running_execs,
        successful_executions=success_execs,
        failed_executions=failed_execs,
    )
