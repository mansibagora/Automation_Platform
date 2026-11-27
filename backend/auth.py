import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, Header, HTTPException
from config import settings
from database import get_db
from schemas import UserOut


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _sign_payload(payload_b64: str) -> str:
    sig = hmac.new(
        settings.portal_secret_key.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return _b64url_encode(sig)


def create_session_token(username: str) -> str:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.session_ttl_minutes)
    token_id = secrets.token_urlsafe(24)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO sessions (token_id, username, expires_at, revoked, created_at) VALUES (?, ?, ?, 0, ?)",
        (token_id, username, expires_at.isoformat(), now.isoformat()),
    )
    conn.commit()
    conn.close()

    payload = {
        "jti": token_id,
        "sub": username,
        "exp": int(expires_at.timestamp()),
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig_b64 = _sign_payload(payload_b64)
    return f"{payload_b64}.{sig_b64}"


def _decode_and_verify_token(token: str) -> dict:
    try:
        payload_b64, sig_b64 = token.split(".", 1)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid authentication token")

    expected_sig = _sign_payload(payload_b64)
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise HTTPException(status_code=401, detail="Invalid authentication signature")

    try:
        payload = json.loads(_b64url_decode(payload_b64))
    except Exception:
        raise HTTPException(status_code=401, detail="Malformed authentication token")

    if int(payload.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
        raise HTTPException(status_code=401, detail="Session expired. Please log in again.")

    return payload


def revoke_session_token(token: str) -> Optional[str]:
    payload = _decode_and_verify_token(token)
    token_id = payload.get("jti")
    username = payload.get("sub")
    if token_id:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE sessions SET revoked = 1 WHERE token_id = ?", (token_id,))
        conn.commit()
        conn.close()
    return username


def revoke_user_sessions(username: str, except_token_id: Optional[str] = None) -> None:
    conn = get_db()
    cursor = conn.cursor()
    if except_token_id:
        cursor.execute(
            "UPDATE sessions SET revoked = 1 WHERE username = ? AND token_id != ?",
            (username, except_token_id),
        )
    else:
        cursor.execute("UPDATE sessions SET revoked = 1 WHERE username = ?", (username,))
    conn.commit()
    conn.close()


def extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required")
    token = authorization.replace("Bearer ", "", 1).strip()
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")
    return token


def get_current_user(authorization: Optional[str] = Header(None)) -> UserOut:
    token = extract_bearer_token(authorization)
    payload = _decode_and_verify_token(token)
    token_id = payload.get("jti")
    username = payload.get("sub")

    if not token_id or not username:
        raise HTTPException(status_code=401, detail="Invalid session token")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT revoked, expires_at FROM sessions WHERE token_id = ? AND username = ?",
        (token_id, username),
    )
    sess = cursor.fetchone()
    if not sess or sess["revoked"]:
        conn.close()
        raise HTTPException(status_code=401, detail="Session has been revoked. Please log in again.")

    if datetime.fromisoformat(sess["expires_at"]) < datetime.now(timezone.utc):
        conn.close()
        raise HTTPException(status_code=401, detail="Session expired. Please log in again.")

    cursor.execute(
        "SELECT username, email, name, role, must_change_password, is_active FROM users WHERE username = ?",
        (username,),
    )
    row = cursor.fetchone()
    conn.close()

    if not row or not row["is_active"]:
        raise HTTPException(status_code=401, detail="User account not found or disabled")

    return UserOut(
        username=row["username"],
        email=row["email"],
        name=row["name"],
        role=row["role"],
        must_change_password=bool(row["must_change_password"]),
        is_active=bool(row["is_active"]),
    )


def get_active_user(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    if current_user.must_change_password:
        raise HTTPException(
            status_code=403,
            detail="Temporary password must be changed before accessing portal resources",
        )
    return current_user


def require_admin(current_user: UserOut = Depends(get_active_user)) -> UserOut:
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator privileges required")
    return current_user
