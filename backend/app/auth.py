"""Local accounts and role-based permissions.

Admin access retains the existing backend/data/admin_access.txt password.
Staff passwords use the existing salted PBKDF2 store. Missing roles mean viewer.
All sessions are HttpOnly cookies, with CSRF checks on state-changing requests.
For public deployment: HTTPS, secure cookies, persistent session storage, audit
logs and a database with multi-process transaction guarantees are required.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from .backups import preserve_previous
from pydantic import BaseModel, Field

COOKIE_NAME = "agroradar_session"
SESSION_SECONDS = 8 * 60 * 60
HASH_ITERATIONS = 260_000
DATA_DIR = Path(os.getenv('AGRORADAR_DATA_DIR', str(Path(__file__).resolve().parents[1] / 'data')))
PASSWORD_FILE = DATA_DIR / 'admin_access.txt'
USERS_FILE = DATA_DIR / 'viewer_accounts.json'

_LOCK = threading.RLock()
# opaque cookie token -> (expiry, csrf, username, immutable account id)
_SESSIONS: dict[str, tuple[float, str, str, str]] = {}
_FAILED_LOGINS: dict[str, list[float]] = {}
router = APIRouter(prefix="/api/auth", tags=["Авторизация и роли"])
StaffRole = Literal["viewer", "agronomist", "manager"]


class LoginRequest(BaseModel):
    # Default keeps the original administrator password-only clients functional.
    username: str = Field(default="admin", min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=256)


class ViewerCreate(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=10, max_length=128)
    role: StaffRole = "viewer"


class UserRoleUpdate(BaseModel):
    role: StaffRole


class ViewerPasswordUpdate(BaseModel):
    password: str = Field(min_length=10, max_length=128)


def admin_password() -> str:
    """Preserve legacy password generation and .env override unchanged."""
    configured = os.getenv("AGRORADAR_ADMIN_PASSWORD", "").strip()
    if configured:
        return configured
    with _LOCK:
        try:
            if PASSWORD_FILE.exists():
                password = PASSWORD_FILE.read_text(encoding="utf-8").strip()
                if len(password) < 20:
                    raise RuntimeError("Пароль администратора в файле слишком короткий.")
                return password
            PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
            password = secrets.token_urlsafe(24)
            try:
                fd = os.open(PASSWORD_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                return PASSWORD_FILE.read_text(encoding="utf-8").strip()
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(password + "\n")
            return password
        except OSError as exc:
            raise RuntimeError("Не удалось создать пароль. Проверь backend/data или AGRORADAR_ADMIN_PASSWORD.") from exc


def _read_viewers() -> dict[str, dict]:
    """Never overwrite an invalid or corrupted account store."""
    if not USERS_FILE.exists():
        return {}
    try:
        data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Файл пользователей недоступен или повреждён. Восстанови резервную копию.") from exc
    users = data.get("users") if isinstance(data, dict) else None
    if not isinstance(users, dict) or not all(isinstance(v, dict) for v in users.values()):
        raise HTTPException(500, "Неверный формат хранилища пользователей.")
    ids = set()
    for user in users.values():
        key = user.get("id")
        if (not isinstance(key, str) or not key or key == "admin" or key in ids
                or user.get("role", "viewer") not in ("viewer", "agronomist", "manager")):
            raise HTTPException(500, "Повреждён идентификатор или роль пользователя.")
        ids.add(key)
    return users


def agronomist_name(account_id: str) -> str:
    """Resolve assignments by immutable account id, never by display name."""
    with _LOCK:
        for username, record in _read_viewers().items():
            if record["id"] == account_id and record.get("role") == "agronomist":
                return username
    raise HTTPException(422, "Выбери действующую учётную запись агронома.")


def _save_viewers(users: dict[str, dict]) -> None:
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    preserve_previous(USERS_FILE)
    temporary = USERS_FILE.with_name(USERS_FILE.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "users": users}, handle, ensure_ascii=False, indent=2)
        temporary.replace(USERS_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def _username(value: str) -> str:
    username = value.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{2,31}", username):
        raise HTTPException(422, "Логин: 3–32 символа, латиница, цифры, точка, дефис или подчёркивание; начинается с буквы.")
    if username == "admin":
        raise HTTPException(409, "Имя admin зарезервировано.")
    return username


def _new_verifier(password: str) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, HASH_ITERATIONS)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": HASH_ITERATIONS}


def _verify_viewer(password: str, record: dict) -> bool:
    try:
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["hash"])
        count = int(record["iterations"])
        if len(salt) < 16 or len(expected) != 32 or not 100_000 <= count <= 1_000_000:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, count)
        return secrets.compare_digest(actual, expected)
    except (KeyError, TypeError, ValueError):
        return False


def local_client(request: Request) -> bool:
    """Ignore Host and proxy forwarding headers; trust the actual TCP peer."""
    try:
        peer = ipaddress.ip_address(request.client.host if request.client else "")
        return peer.is_loopback or bool(getattr(peer, "ipv4_mapped", None)
                                        and peer.ipv4_mapped.is_loopback)
    except ValueError:
        return False


def wifi_demo_mode() -> bool:
    return os.getenv("AGRORADAR_WIFI_DEMO", "") == "1"


def authenticated_session(request: Request) -> tuple[str, str] | None:
    token = request.cookies.get(COOKIE_NAME, "")
    if not token:
        return None
    with _LOCK:
        record = _SESSIONS.get(token)
        if record is None:
            return None
        expires_at, csrf_token, _, _ = record
        if time.monotonic() >= expires_at:
            _SESSIONS.pop(token, None)
            return None
        # session_principal validates the immutable id and current role in one read.
        return token, csrf_token


def session_principal(session: tuple[str, str]) -> dict | None:
    with _LOCK:
        record = _SESSIONS.get(session[0])
        if not record:
            return None
        username = record[2]
        role = "admin"
        if username != "admin":
            user = _read_viewers().get(username)
            if not user or user["id"] != record[3]:
                _SESSIONS.pop(session[0], None)
                return None
            role = user.get("role", "viewer")
        return {"username": username, "role": role, "account_id": record[3]}


def _check_login_limit(client_ip: str) -> None:
    now = time.monotonic()
    with _LOCK:
        attempts = [t for t in _FAILED_LOGINS.get(client_ip, []) if now - t < 300]
        _FAILED_LOGINS[client_ip] = attempts
        if len(attempts) >= 8:
            raise HTTPException(429, "Слишком много попыток входа. Повтори через 5 минут.")


@router.get("/status")
def auth_status(request: Request):
    admin_password()  # preserve automatic administrator password initialization
    session = authenticated_session(request)
    principal = session_principal(session) if session else None
    return {"authenticated": principal is not None, "csrf_token": session[1] if principal else None,
            "username": principal["username"] if principal else None,
            "account_id": principal["account_id"] if principal else None,
            "role": principal["role"] if principal else None,
            "session_hours": SESSION_SECONDS // 3600}


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response):
    ip = request.client.host if request.client else "unknown"
    _check_login_limit(ip)
    username = payload.username.strip().lower()
    if wifi_demo_mode() and username == "admin" and not local_client(request):
        # Never transmit the long-term administrator password over LAN HTTP.
        raise HTTPException(403, "Администратор может входить только с ноутбука. "
                                  "Для телефона используй личную учётную запись сотрудника.")
    account_id = "admin"
    if username == "admin":
        expected = hashlib.sha256(admin_password().encode("utf-8")).digest()
        supplied = hashlib.sha256(payload.password.encode("utf-8")).digest()
        valid = secrets.compare_digest(expected, supplied)
    else:
        with _LOCK:
            record = _read_viewers().get(username)
        valid = _verify_viewer(payload.password, record) if record else False
    if not valid:
        with _LOCK:
            _FAILED_LOGINS.setdefault(ip, []).append(time.monotonic())
        raise HTTPException(401, "Неверный логин или пароль.")
    with _LOCK:
        role = "admin"
        if username != "admin":
            # A password or role may have changed during the PBKDF2 calculation.
            if not record or _read_viewers().get(username) != record:
                raise HTTPException(401, "Учётная запись изменена. Повтори вход.")
            account_id = record["id"]
            role = record.get("role", "viewer")
        _FAILED_LOGINS.pop(ip, None)
        token, csrf_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        _SESSIONS[token] = (time.monotonic() + SESSION_SECONDS, csrf_token, username, account_id)
    response.set_cookie(key=COOKIE_NAME, value=token, max_age=SESSION_SECONDS,
                        httponly=True, secure=os.getenv("AGRORADAR_SECURE_COOKIES", "") == "1",
                        samesite="strict", path="/api")
    return {"authenticated": True, "csrf_token": csrf_token,
            "username": username, "account_id": account_id, "role": role}


@router.post("/logout")
def logout(request: Request, response: Response):
    session = authenticated_session(request)
    if session:
        with _LOCK:
            _SESSIONS.pop(session[0], None)
    response.delete_cookie(COOKIE_NAME, path="/api", samesite="strict")
    return {"authenticated": False}


@router.get("/users")
def list_users():
    with _LOCK:
        viewers = _read_viewers()
        return {"users": [
            {"username": name, "role": details.get("role", "viewer"), "account_id": details["id"],
             "created_at": details.get("created_at")}
            for name, details in sorted(viewers.items())
        ]}


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(payload: ViewerCreate):
    username = _username(payload.username)
    with _LOCK:
        viewers = _read_viewers()
        if username in viewers:
            raise HTTPException(409, "Пользователь с таким логином уже существует.")
        if len(viewers) >= 100:
            raise HTTPException(422, "Достигнут лимит 100 пользователей.")
        record = {"id": uuid.uuid4().hex, "role": payload.role,
                  "created_at": datetime.now(timezone.utc).isoformat(),
                  **_new_verifier(payload.password)}
        viewers[username] = record
        _save_viewers(viewers)
        return {"created": True, "user": {"username": username, "role": payload.role,
                "account_id": record["id"], "created_at": record["created_at"]}}


def _revoke_user_sessions(username: str) -> None:
    for token, record in list(_SESSIONS.items()):
        if record[2] == username:
            _SESSIONS.pop(token, None)


@router.put("/users/{username}/role")
def update_user_role(username: str, payload: UserRoleUpdate):
    username = _username(username)
    with _LOCK:
        users = _read_viewers()
        if username not in users:
            raise HTTPException(404, "Пользователь не найден.")
        users[username]["role"] = payload.role
        _save_viewers(users)
        _revoke_user_sessions(username)
    return {"updated": True, "username": username, "role": payload.role, "sessions_revoked": True}


@router.put("/users/{username}/password")
def update_user_password(username: str, payload: ViewerPasswordUpdate):
    username = _username(username)
    with _LOCK:
        viewers = _read_viewers()
        if username not in viewers:
            raise HTTPException(404, "Пользователь не найден.")
        viewers[username].update(_new_verifier(payload.password))
        _save_viewers(viewers)
        _revoke_user_sessions(username)
    return {"updated": True, "username": username, "sessions_revoked": True}


@router.delete("/users/{username}")
def delete_user(username: str):
    username = _username(username)
    with _LOCK:
        viewers = _read_viewers()
        if username not in viewers:
            raise HTTPException(404, "Пользователь не найден.")
        viewers.pop(username)
        _save_viewers(viewers)
        _revoke_user_sessions(username)
    return {"deleted": True, "username": username, "sessions_revoked": True}


_STAFF_WRITES = {
    ("POST", "/api/ai/chat"), ("POST", "/api/auth/logout"),
    ("PUT", "/api/me/layouts"), ("PUT", "/api/me/onboarding"),
}
_AGRONOMIST_WRITES = (
    ("POST", r"/api/fields/[0-9]+/observations"),
    ("PUT", r"/api/fields/[0-9]+/seasons/[0-9]+"),
    ("PUT", r"/api/operations/tasks/[0-9]+"),
    ("POST", r"/api/inspections"),
    ("PUT", r"/api/inspections/[0-9]+"),
    ("POST", r"/api/inspections/[0-9]+/photos"),
    ("DELETE", r"/api/inspections/[0-9]+/photos/[0-9]+"),
    ("POST", r"/api/works"),
)


def _can_write(role: str, method: str, path: str) -> bool:
    if role == "admin" or (method, path) in _STAFF_WRITES:
        return True
    # Resource ownership and allowed attributes are additionally enforced in the routes.
    return role == "agronomist" and any(
        method == verb and re.fullmatch(pattern, path)
        for verb, pattern in _AGRONOMIST_WRITES
    )


async def auth_guard(request: Request, call_next):
    """Enforce server-side roles and CSRF before dispatching mutations."""
    path = request.url.path
    protected = (path.startswith("/api/") and path not in (
        "/api/health", "/api/auth/login", "/api/auth/status",
    )) or path in ("/docs", "/redoc", "/openapi.json")
    if protected:
        try:
            session = authenticated_session(request)
            principal = session_principal(session) if session else None
        except HTTPException as error:
            # Middleware runs outside FastAPI's route exception handler. A broken
            # account store must deny access and return a readable response.
            return JSONResponse(status_code=error.status_code, content={"detail": error.detail},
                                headers={"Cache-Control": "no-store"})
        if principal is None:
            return JSONResponse(status_code=401, content={"detail": "Требуется вход в AgroRadar AI."},
                                headers={"Cache-Control": "no-store"})
        role = principal["role"]
        if wifi_demo_mode() and role == "admin" and not local_client(request):
            return JSONResponse(status_code=403,
                                content={"detail": "Административный доступ разрешён только на ноутбуке."},
                                headers={"Cache-Control": "no-store"})
        admin_only = (path.startswith(("/api/auth/users", "/api/admin/"))
                      or re.fullmatch(r"/api/fields/[^/]+/activity", path)
                      or path in ("/api/operations/activity", "/docs", "/redoc", "/openapi.json"))
        if admin_only and role != "admin":
            return JSONResponse(status_code=403, content={"detail": "Доступ только для администратора."},
                                headers={"Cache-Control": "no-store"})
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            provided = request.headers.get("X-Agro-CSRF", "")
            if not provided.isascii() or not secrets.compare_digest(provided, session[1]):
                return JSONResponse(status_code=403,
                    content={"detail": "Неверный CSRF-токен. Обнови страницу и войди снова."},
                    headers={"Cache-Control": "no-store"})
            if not _can_write(role, request.method.upper(), path):
                return JSONResponse(status_code=403,
                    content={"detail": "Недостаточно прав для этого действия."},
                    headers={"Cache-Control": "no-store"})
        request.state.agro_user = principal
    response = await call_next(request)
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response
