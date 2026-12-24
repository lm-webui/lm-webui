"""
Authentication Routes

This module provides the FastAPI routes for authentication including:
- User registration and login
- Token refresh and logout
- User management
"""

from fastapi import APIRouter, HTTPException, Response, Depends, Cookie, Request
import os
import secrets
import time
from pydantic import BaseModel
from app.database import get_db
from app.security.auth.core import create_access_token, create_refresh_token, verify_token, pwd_context, hash_password, verify_password, validate_password
from app.security.auth.dependencies import get_current_user, get_permissions_for_role
from app.security.rate_limit import login_attempts, login_ip_attempts, pairing_attempts
from app.services.audit import log_action

router = APIRouter(prefix="/api/auth")

_pairing_tokens: dict[str, tuple[int, str]] = {}

_DUMMY_HASH: str | None = None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _verify_or_dummy(password: str, password_hash: str | None) -> bool:
    """Constant-ish time: unknown emails still pay for one hash verification."""
    global _DUMMY_HASH
    if not password_hash:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
        verify_password(password, _DUMMY_HASH)
        return False
    return verify_password(password, password_hash)

class LoginRequest(BaseModel):
    email: str
    password: str
    remember_me: bool = True


def _cookie_secure(request: Request) -> bool:
    """True when the request actually arrived over HTTPS, directly or via a proxy.

    Cookie flags live here so they can't drift between call sites — every auth cookie
    was previously written with a hardcoded secure=False, which sends the token in
    cleartext on any non-loopback deployment. Stays False on the plain-HTTP LAN setups
    this app explicitly supports.
    """
    return (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https")


def _set_auth_cookies(response: Response, request: Request, access: str, refresh: str,
                      access_max_age: int | None = None,
                      refresh_max_age: int | None = None) -> None:
    """Set both auth cookies with one set of flags."""
    secure = _cookie_secure(request)
    response.set_cookie("access_token", access, httponly=True, secure=secure,
                        samesite="lax", path="/", max_age=access_max_age)
    response.set_cookie("refresh_token", refresh, httponly=True, secure=secure,
                        samesite="lax", path="/", max_age=refresh_max_age)


@router.post("/pairing/create")
async def create_pairing(request: Request, user: dict = Depends(get_current_user)):
    """Create a single-use five-minute mobile pairing link."""
    if user.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    token = secrets.token_urlsafe(32)
    _pairing_tokens[token] = (int(user["id"]), time.time() + 300)
    origin = str(request.base_url).rstrip("/")
    return {"url": f"{origin}/pair#token={token}", "expires_in": 300}


@router.post("/pairing/exchange")
async def exchange_pairing(token: str, request: Request, response: Response):
    """Exchange a one-time pairing token for normal auth cookies."""
    ip_key = f"pairing:{_client_ip(request)}"
    wait = pairing_attempts.retry_after(ip_key)
    if wait:
        raise HTTPException(429, "Too many attempts. Try again later.", headers={"Retry-After": str(wait)})
    entry = _pairing_tokens.pop(token, None)
    if not entry or entry[1] < time.time():
        pairing_attempts.record_failure(ip_key)
        raise HTTPException(401, "Pairing link expired or already used")
    pairing_attempts.clear(ip_key)
    user_id = entry[0]
    db = get_db()
    try:
        user = db.execute("SELECT email, role FROM users WHERE id = ?", (user_id,)).fetchone()
    finally:
        db.close()
    if not user:
        raise HTTPException(401, "Pairing user no longer exists")
    permissions = get_permissions_for_role(user[1])
    access = create_access_token(user_id, role=user[1], permissions=permissions)
    refresh = create_refresh_token(user_id, role=user[1], permissions=permissions)
    _set_auth_cookies(response, request, access, refresh, access_max_age=3600,
                      refresh_max_age=604800)
    return {"user": {"id": user_id, "email": user[0], "role": user[1]}}

@router.post("/login")
async def login(req: LoginRequest, request: Request, response: Response):
    """Login user and set JWT tokens as httpOnly cookies"""
    from app.database.sqlite.connection_pool import database_manager

    email = (req.email or "").strip().lower()
    ip = _client_ip(request)
    email_key = f"login:{email}:{ip}"
    ip_key = f"login-ip:{ip}"
    wait = max(login_attempts.retry_after(email_key), login_ip_attempts.retry_after(ip_key))
    if wait:
        raise HTTPException(429, "Too many failed login attempts. Try again later.",
                            headers={"Retry-After": str(wait)})

    with database_manager.transaction() as conn:
        user = conn.execute("SELECT id, password_hash, role, COALESCE(status, 'active') FROM users WHERE email = ?", (email,)).fetchone()
        if not _verify_or_dummy(req.password, user[1] if user else None):
            login_attempts.record_failure(email_key)
            login_ip_attempts.record_failure(ip_key)
            raise HTTPException(401, "Invalid credentials")

        user_id = user[0]
        role = user[2]
        if user[3] == "disabled":
            raise HTTPException(403, "Account disabled")
        conn.execute("UPDATE users SET last_login_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (user_id,))

        # Generate tokens with role and permissions
        permissions = get_permissions_for_role(role)
        access = create_access_token(user_id, role=role, permissions=permissions)
        refresh = create_refresh_token(user_id, role=role, permissions=permissions,
                                       remember=req.remember_me)
        login_attempts.clear(email_key)

        # Set both tokens as httpOnly cookies
        # remember_me=true: persistent cookies (survive browser restart)
        # remember_me=false: session cookies (cleared on browser close)
        access_max_age = 60*60 if req.remember_me else None
        refresh_max_age = 7*24*60*60 if req.remember_me else None

        _set_auth_cookies(response, request, access, refresh,
                          access_max_age=access_max_age, refresh_max_age=refresh_max_age)

        log_action(user_id=user_id, action="user.login")
        return {"user": {"id": user_id, "email": email, "role": role}, "access_token": access}

@router.post("/refresh")
async def refresh(request: Request, response: Response, refresh_token: str = Cookie(None)):
    """Rotate access + refresh cookies (sliding 7-day refresh window).

    Role/permissions/status are re-read from the DB so demotions and disabled accounts
    take effect at refresh time instead of riding the stale JWT claims.
    """
    if not refresh_token:
        raise HTTPException(401, "No refresh token")

    try:
        payload = verify_token(refresh_token, expected_type="refresh")
    except Exception:
        raise HTTPException(401, "Invalid refresh token")

    db = get_db()
    try:
        row = db.execute(
            "SELECT role, COALESCE(status, 'active') FROM users WHERE id = ?",
            (payload["id"],),
        ).fetchone()
    finally:
        db.close()
    if not row or row[1] == "disabled":
        raise HTTPException(401, "Invalid refresh token")

    role = row[0]
    permissions = get_permissions_for_role(role)
    new_access = create_access_token(payload["id"], role=role, permissions=permissions)
    remember = payload.get("remember", True)
    try:
        from app.core.config_manager import get_security_config
        _, days = get_security_config().access_token_expire_minutes, get_security_config().refresh_token_expire_days
    except Exception:
        days = 7
    new_refresh = create_refresh_token(payload["id"], role=role, permissions=permissions,
                                       remember=remember)

    # Sliding window: active sessions never expire; cookie type mirrors remember_me.
    _set_auth_cookies(response, request, new_access, new_refresh,
                      access_max_age=60 * 60 if remember else None,
                      refresh_max_age=days * 24 * 60 * 60 if remember else None)
    return {"message": "Token refreshed successfully", "access_token": new_access}

@router.post("/logout")
async def logout(response: Response):
    """Logout user by clearing both token cookies"""
    response.delete_cookie("access_token")
    response.delete_cookie("refresh_token")
    log_action(action="user.logout")
    return {"message": "Logged out"}

@router.post("/register")
async def register(req: LoginRequest, request: Request, response: Response):
    """Register a new user and set JWT tokens as httpOnly cookies"""
    from app.database.sqlite.connection_pool import database_manager

    email = (req.email or "").strip().lower()
    try:
        validate_password(req.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    with database_manager.transaction() as conn:
        if os.getenv("APP_AUTH_ALLOW_REGISTRATION", "false").lower() == "false":
            existing_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if existing_count > 0:
                raise HTTPException(403, "Public registration is disabled")
        # Check if user already exists
        cursor = conn.execute("SELECT id FROM users WHERE email = ?", (email,))
        existing = cursor.fetchone()
        if existing:
            raise HTTPException(400, "User already exists")

        # Determine role - first user is admin
        cursor = conn.execute("SELECT COUNT(*) FROM users")
        user_count = cursor.fetchone()[0]
        role = "admin" if user_count == 0 else "user"

        # Create user
        password_hash = hash_password(req.password)
        cursor = conn.execute(
            "INSERT INTO users (email, password_hash, role) VALUES (?, ?, ?)",
            (email, password_hash, role)
        )
        user_id = cursor.lastrowid

        # Generate tokens with role and permissions
        permissions = get_permissions_for_role(role)
        access = create_access_token(user_id, role=role, permissions=permissions)
        refresh = create_refresh_token(user_id, role=role, permissions=permissions,
                                       remember=req.remember_me)

        _set_auth_cookies(response, request, access, refresh,
                          access_max_age=60*60, refresh_max_age=7*24*60*60)

        return {"user": {"id": user_id, "email": email, "role": role}, "access_token": access}

@router.get("/me")
async def get_current_user_info(user_id: dict = Depends(get_current_user)):
    """Get current user information using standardized dependency"""
    from app.database.sqlite.connection_pool import database_manager
    
    with database_manager.transaction() as conn:
        user = conn.execute("SELECT id, email, role, COALESCE(status, 'active') FROM users WHERE id = ?", (user_id["id"],)).fetchone()
        if not user:
            raise HTTPException(404, "User not found")

        return {"id": user[0], "email": user[1], "role": user[2], "status": user[3]}

@router.get("/status")
async def get_auth_status():
    """Check if any user exists in the system"""
    from app.database.sqlite.connection_pool import database_manager
    
    with database_manager.transaction() as conn:
        user = conn.execute("SELECT id FROM users LIMIT 1").fetchone()
        return {"hasUser": user is not None}
