import pytest
from httpx import AsyncClient, ASGITransport
import os

# Set test environment
os.environ["PORTAL_DB_PATH"] = "test_portal.db"
os.environ["PORTAL_SECRET_KEY"] = "test-secret"
os.environ["DESIGNATED_APPROVER"] = "approver_user"

from main import app
from database import init_db
from auth import create_session_token

TEST_DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "test_portal.db")


@pytest.fixture(autouse=True)
def setup_test_db():
    init_db()
    yield
    if os.path.exists(TEST_DB):
        try:
            os.remove(TEST_DB)
        except Exception:
            pass


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def auth_headers(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_session_token(username)}"}


# 1. Health, Auth Protection & Catalogue Tests
@pytest.mark.anyio
async def test_health_check(client):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.anyio
async def test_unauthenticated_access_blocked(client):
    for path in ("/api/v1/dashboard/summary", "/api/v1/automations", "/api/v1/requests", "/api/v1/executions", "/api/v1/users"):
        r = await client.get(path)
        assert r.status_code == 401


@pytest.mark.anyio
async def test_automation_catalogue(client):
    r = await client.get("/api/v1/automations", headers=auth_headers("engineer_user"))
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 10  # 10 predefined automations
    for item in items:
        assert item["action"] in ("START", "STOP")
        assert item["os"] in ("Linux", "Windows")
        assert item["category"] in ("SAP HANA", "SAP", "Oracle")


# 2. Input Validation Tests
@pytest.mark.anyio
async def test_submit_missing_sid(client):
    r = await client.post("/api/v1/requests", json={
        "automation_id": "hana-linux-start",
        "sid": "",
        "parameters": {"instance_number": "00"}
    }, headers=auth_headers("engineer_user"))
    assert r.status_code == 422


@pytest.mark.anyio
async def test_submit_missing_required_parameter(client):
    r = await client.post("/api/v1/requests", json={
        "automation_id": "hana-linux-start",
        "sid": "HDB",
        "parameters": {}
    }, headers=auth_headers("engineer_user"))
    assert r.status_code == 422
    assert "Instance Number" in r.json()["detail"]


@pytest.mark.anyio
async def test_submit_valid_request(client):
    r = await client.post("/api/v1/requests", json={
        "automation_id": "hana-linux-start",
        "sid": "HDB",
        "parameters": {"instance_number": "00", "target_host": "hana01.corp"}
    }, headers=auth_headers("engineer_user"))
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "PENDING_APPROVAL"
    assert data["sid"] == "HDB"
    assert data["action"] == "START"
    assert data["requested_by"] == "engineer_user"


# 3. Approval Workflow & Authorization Tests
@pytest.mark.anyio
async def test_unauthorized_approval_denied(client):
    req_headers = auth_headers("engineer_user")
    sub = await client.post("/api/v1/requests", json={
        "automation_id": "oracle-linux-start",
        "sid": "ORCL",
        "parameters": {}
    }, headers=req_headers)
    req_id = sub.json()["id"]

    appr = await client.post(f"/api/v1/requests/{req_id}/approve", json={"comment": "Self-approved"}, headers=req_headers)
    assert appr.status_code == 403
    assert "Only designated approvers" in appr.json()["detail"]


@pytest.mark.anyio
async def test_approver_can_reject_request(client):
    sub = await client.post("/api/v1/requests", json={
        "automation_id": "oracle-linux-stop",
        "sid": "ORCL",
        "parameters": {}
    }, headers=auth_headers("engineer_user"))
    req_id = sub.json()["id"]

    appr_headers = auth_headers("approver_user")
    rej = await client.post(f"/api/v1/requests/{req_id}/reject", json={"comment": "Maintenance window expired"}, headers=appr_headers)
    assert rej.status_code == 200
    assert rej.json()["status"] == "REJECTED"
    assert rej.json()["reviewed_by"] == "approver_user"

    execs = await client.get("/api/v1/executions", headers=appr_headers)
    assert all(e["request_id"] != req_id for e in execs.json())


@pytest.mark.anyio
async def test_approver_can_approve_and_trigger_workflow(client):
    sub = await client.post("/api/v1/requests", json={
        "automation_id": "sap-linux-start",
        "sid": "S4H",
        "parameters": {"instance_number": "01"}
    }, headers=auth_headers("engineer_user"))
    req_id = sub.json()["id"]

    appr_headers = auth_headers("approver_user")
    appr = await client.post(f"/api/v1/requests/{req_id}/approve", json={"comment": "Approved for go-live"}, headers=appr_headers)
    assert appr.status_code == 200
    res = appr.json()
    assert res["status"] == "RUNNING"
    assert res["execution_id"] is not None

    execs = await client.get("/api/v1/executions", headers=appr_headers)
    assert execs.status_code == 200
    matching = [e for e in execs.json() if e["request_id"] == req_id]
    assert len(matching) == 1
    assert matching[0]["workflow_file"] == "sap_start_linux.yml"
    assert matching[0]["github_workflow"] == "sap_start_linux.yml"
    assert matching[0]["sid"] == "S4H"
    assert matching[0]["triggered_by"] == "approver_user"
    assert matching[0]["triggered_at"] is not None


@pytest.mark.anyio
async def test_duplicate_approval_prevented(client):
    sub = await client.post("/api/v1/requests", json={
        "automation_id": "sap-windows-start",
        "sid": "ERP",
        "parameters": {"instance_number": "00"}
    }, headers=auth_headers("engineer_user"))
    req_id = sub.json()["id"]

    appr_headers = auth_headers("approver_user")
    a1 = await client.post(f"/api/v1/requests/{req_id}/approve", headers=appr_headers)
    assert a1.status_code == 200

    a2 = await client.post(f"/api/v1/requests/{req_id}/approve", headers=appr_headers)
    assert a2.status_code == 409


# 4. Status Sync & Dashboard Tests
@pytest.mark.anyio
async def test_execution_status_sync(client):
    sub = await client.post("/api/v1/requests", json={
        "automation_id": "hana-linux-stop",
        "sid": "HDB",
        "parameters": {"instance_number": "00"}
    }, headers=auth_headers("engineer_user"))
    req_id = sub.json()["id"]

    appr_headers = auth_headers("approver_user")
    await client.post(f"/api/v1/requests/{req_id}/approve", headers=appr_headers)

    execs = await client.get("/api/v1/executions", headers=appr_headers)
    exec_id = [e["id"] for e in execs.json() if e["request_id"] == req_id][0]

    sync_resp = await client.post(f"/api/v1/executions/{exec_id}/sync", headers=appr_headers)
    assert sync_resp.status_code == 200
    assert sync_resp.json()["status"] in ("RUNNING", "COMPLETED")


@pytest.mark.anyio
async def test_dashboard_summary(client):
    r = await client.get("/api/v1/dashboard/summary", headers=auth_headers("engineer_user"))
    assert r.status_code == 200
    data = r.json()
    assert "total_requests" in data
    assert "pending_approvals" in data
    assert "running_executions" in data
    assert "successful_executions" in data
    assert "failed_executions" in data


# 5. Login, Forced Password Change, Logout & Admin User Management Tests
@pytest.mark.anyio
async def test_login_forced_password_change_logout_and_user_management(client):
    admin_hdrs = auth_headers("admin_user")

    # Initial bootstrap admins exist with must_change_password=True
    users_resp = await client.get("/api/v1/users", headers=admin_hdrs)
    assert users_resp.status_code == 200
    emails = {u["email"]: u for u in users_resp.json()}
    assert "mansi.bagora@matthey.com" in emails
    assert "arghya.singhroy@matthey.com" in emails
    assert emails["mansi.bagora@matthey.com"]["role"] == "admin"
    assert emails["mansi.bagora@matthey.com"]["must_change_password"] is True
    assert emails["arghya.singhroy@matthey.com"]["role"] == "admin"
    assert emails["arghya.singhroy@matthey.com"]["must_change_password"] is True

    # Non-admin (requester & approver) cannot access user management or privilege assignment
    req_users = await client.get("/api/v1/users", headers=auth_headers("engineer_user"))
    assert req_users.status_code == 403
    appr_users = await client.get("/api/v1/users", headers=auth_headers("approver_user"))
    assert appr_users.status_code == 403
    appr_create = await client.post("/api/v1/users", json={
        "email": "blocked@matthey.com",
        "name": "Blocked",
        "role": "admin",
        "temporary_password": "TempUserPass!99",
    }, headers=auth_headers("approver_user"))
    assert appr_create.status_code == 403

    # Requester cannot access pending approvals endpoint
    req_pending = await client.get("/api/v1/approvals/pending", headers=auth_headers("engineer_user"))
    assert req_pending.status_code == 403
    appr_pending = await client.get("/api/v1/approvals/pending", headers=auth_headers("approver_user"))
    assert appr_pending.status_code == 200

    # Admin creates a new user with temporary password
    create_resp = await client.post("/api/v1/users", json={
        "email": "test.operator@matthey.com",
        "name": "Test Operator",
        "role": "requester",
        "temporary_password": "TempUserPass!99",
        "must_change_password": True
    }, headers=admin_hdrs)
    assert create_resp.status_code == 200
    assert create_resp.json()["must_change_password"] is True

    # Bad password fails
    bad_login = await client.post("/api/v1/auth/login", json={
        "email": "test.operator@matthey.com",
        "password": "WrongPassword!"
    })
    assert bad_login.status_code == 401

    # Valid login succeeds with must_change_password=True
    login_resp = await client.post("/api/v1/auth/login", json={
        "email": "test.operator@matthey.com",
        "password": "TempUserPass!99"
    })
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    user_hdrs = {"Authorization": f"Bearer {token}"}
    assert login_resp.json()["user"]["must_change_password"] is True

    # Dashboard is blocked until temporary password is changed
    blocked_dash = await client.get("/api/v1/dashboard/summary", headers=user_hdrs)
    assert blocked_dash.status_code == 403

    # Change password succeeds and unlocks dashboard
    ch_resp = await client.post("/api/v1/auth/change-password", json={
        "current_password": "TempUserPass!99",
        "new_password": "NewSecurePassword!123"
    }, headers=user_hdrs)
    assert ch_resp.status_code == 200
    assert ch_resp.json()["must_change_password"] is False

    ok_dash = await client.get("/api/v1/dashboard/summary", headers=user_hdrs)
    assert ok_dash.status_code == 200

    # Logout revokes session token
    logout_resp = await client.post("/api/v1/auth/logout", headers=user_hdrs)
    assert logout_resp.status_code == 200

    revoked_me = await client.get("/api/v1/auth/me", headers=user_hdrs)
    assert revoked_me.status_code == 401


# 6. Real GitHub Dispatch, Sync & Connectivity Health Tests (Mocked HTTPX Transport)
@pytest.mark.anyio
async def test_github_health_endpoint_permissions_and_mock_mode(client):
    req_health = await client.get("/api/v1/github/health", headers=auth_headers("engineer_user"))
    assert req_health.status_code == 403

    admin_health = await client.get("/api/v1/github/health", headers=auth_headers("admin_user"))
    assert admin_health.status_code == 200
    assert admin_health.json()["mode"] == "MOCK"


@pytest.mark.anyio
async def test_real_github_dispatch_and_sync_with_mock_transport(client, monkeypatch):
    import json as json_lib
    import httpx
    import github_service
    from config import settings

    monkeypatch.setattr(settings, "github_token", "ghp_test_token")
    monkeypatch.setattr(settings, "github_repo", "test-org/test-ansible-repo")
    monkeypatch.setattr(settings, "force_mock_mode", False)
    monkeypatch.setattr(settings, "github_run_lookup_attempts", 1)
    monkeypatch.setattr(settings, "github_run_lookup_delay_seconds", 0.0)

    captured_dispatch_payloads = []
    now_iso = "2099-01-01T00:00:00Z"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/dispatches"):
            captured_dispatch_payloads.append(json_lib.loads(request.content.decode("utf-8")))
            return httpx.Response(204)
        if request.method == "GET" and "/actions/workflows/" in url and "/runs" in url:
            return httpx.Response(200, json={
                "workflow_runs": [{
                    "id": 987654321,
                    "html_url": "https://github.com/test-org/test-ansible-repo/actions/runs/987654321",
                    "created_at": now_iso,
                }]
            })
        if request.method == "GET" and url.endswith("/actions/runs/987654321"):
            return httpx.Response(200, json={
                "id": 987654321,
                "status": "completed",
                "conclusion": "success",
                "html_url": "https://github.com/test-org/test-ansible-repo/actions/runs/987654321",
            })
        if request.method == "GET" and url.endswith("/actions/runs/987654321/jobs"):
            return httpx.Response(200, json={
                "jobs": [{
                    "name": "run-ansible",
                    "status": "completed",
                    "conclusion": "success",
                    "steps": [{"name": "Execute playbook", "conclusion": "success"}],
                }]
            })
        return httpx.Response(404, json={"message": "Not found"})

    transport = httpx.MockTransport(handler)
    orig_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr(github_service.httpx, "AsyncClient", patched_client)

    sub = await client.post("/api/v1/requests", json={
        "automation_id": "hana-linux-start",
        "sid": "HDB",
        "parameters": {"instance_number": "00", "action": "STOP"}
    }, headers=auth_headers("engineer_user"))
    assert sub.status_code == 200
    req_id = sub.json()["id"]

    appr_headers = auth_headers("approver_user")
    appr = await client.post(f"/api/v1/requests/{req_id}/approve", headers=appr_headers)
    assert appr.status_code == 200
    assert appr.json()["status"] == "RUNNING"

    # Verify exact mapped inputs and enforced fixed action (START, not STOP)
    assert len(captured_dispatch_payloads) == 1
    sent = captured_dispatch_payloads[0]
    assert sent["ref"] == "main"
    assert sent["inputs"] == {"sid": "HDB", "action": "START", "instance_number": "00"}

    execs = await client.get("/api/v1/executions", headers=appr_headers)
    matching = [e for e in execs.json() if e["request_id"] == req_id]
    assert len(matching) == 1
    exec_id = matching[0]["id"]
    assert matching[0]["github_run_id"] == "987654321"
    assert matching[0]["github_run_url"] == "https://github.com/test-org/test-ansible-repo/actions/runs/987654321"

    sync_resp = await client.post(f"/api/v1/executions/{exec_id}/sync", headers=appr_headers)
    assert sync_resp.status_code == 200
    assert sync_resp.json()["status"] == "COMPLETED"
    assert sync_resp.json()["conclusion"] == "success"

    execs_after = await client.get("/api/v1/executions", headers=appr_headers)
    updated = [e for e in execs_after.json() if e["id"] == exec_id][0]
    assert updated["status"] == "COMPLETED"
    assert "run-ansible: completed (success)" in updated["log_summary"]


@pytest.mark.anyio
async def test_real_github_dispatch_422_marks_failed(client, monkeypatch):
    import httpx
    import github_service
    from config import settings

    monkeypatch.setattr(settings, "github_token", "ghp_test_token")
    monkeypatch.setattr(settings, "github_repo", "test-org/test-ansible-repo")
    monkeypatch.setattr(settings, "force_mock_mode", False)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "Unexpected inputs provided: ['extra']"})

    transport = httpx.MockTransport(handler)
    orig_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr(github_service.httpx, "AsyncClient", patched_client)

    sub = await client.post("/api/v1/requests", json={
        "automation_id": "oracle-linux-start",
        "sid": "ORCL",
        "parameters": {}
    }, headers=auth_headers("engineer_user"))
    req_id = sub.json()["id"]

    appr_headers = auth_headers("approver_user")
    appr = await client.post(f"/api/v1/requests/{req_id}/approve", headers=appr_headers)
    assert appr.status_code == 200
    assert appr.json()["status"] == "FAILED"

    execs = await client.get("/api/v1/executions", headers=appr_headers)
    matching = [e for e in execs.json() if e["request_id"] == req_id]
    assert len(matching) == 1
    assert matching[0]["status"] == "FAILED"
    assert "422" in matching[0]["log_summary"]
