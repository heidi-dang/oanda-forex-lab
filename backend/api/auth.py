"""Owner-only password authentication with opaque, revocable sessions."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, cast
from urllib.parse import urlsplit
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.storage.database import get_db_session
from backend.storage.models import AuthSession, LoginAttempt, OwnerCredential

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
SESSION_COOKIE = "oanda_forex_lab_session"
SESSION_TTL = timedelta(minutes=30)
LOGIN_LIMIT = 5
LOGIN_WINDOW_SECONDS = 900
password_hasher = PasswordHasher()


class LoginInput(BaseModel):
    password: SecretStr = Field(min_length=1, max_length=1024)


class OwnerSetupInput(BaseModel):
    model_config = ConfigDict(
        alias_generator=lambda name: (
            name.split("_")[0] + "".join(part.title() for part in name.split("_")[1:])
        ),
        populate_by_name=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    setup_token: SecretStr = Field(min_length=32, max_length=1024)
    password: SecretStr = Field(min_length=12, max_length=1024)


class OwnerSetupStatus(BaseModel):
    model_config = ConfigDict(
        alias_generator=lambda name: (
            name.split("_")[0] + "".join(part.title() for part in name.split("_")[1:])
        ),
        populate_by_name=True,
    )

    setup_available: bool


class SessionStatus(BaseModel):
    model_config = ConfigDict(
        alias_generator=lambda name: (
            name.split("_")[0] + "".join(part.title() for part in name.split("_")[1:])
        ),
        populate_by_name=True,
    )

    authenticated: bool
    csrf_token: str | None


def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _secret(settings: Settings) -> bytes:
    if settings.session_secret is None:
        raise HTTPException(status_code=503, detail="Service is not configured")
    try:
        return settings.session_secret.get_secret_value().encode("utf-8")
    except UnicodeEncodeError as error:
        raise HTTPException(status_code=503, detail="Service is not configured") from error


def _csrf_token(session_token: str, settings: Settings) -> str:
    digest = hmac.new(_secret(settings), session_token.encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()


def _csrf_valid(session_token: str, supplied: str, settings: Settings) -> bool:
    return hmac.compare_digest(_csrf_token(session_token, settings), supplied)


def authenticate_owner_request(
    request: Request,
    settings: Settings,
    db: Session,
    *,
    require_csrf: bool = False,
    require_recent_auth: bool = False,
) -> AuthSession:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    stored = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == token_hash,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
    )
    if stored is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if require_csrf:
        _require_same_origin(request, settings)
        supplied = request.headers.get("x-csrf-token", "")
        if not supplied or not _csrf_valid(token, supplied, settings):
            raise HTTPException(status_code=403, detail="Request could not be verified")
    if require_recent_auth:
        created_at = stored.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        if now - created_at > timedelta(minutes=5):
            raise HTTPException(status_code=403, detail="Recent authentication is required")
    return stored


def _require_same_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if not origin:
        raise HTTPException(status_code=403, detail="Request origin is not allowed")
    if settings.app_public_origin is not None:
        expected = settings.app_public_origin.rstrip("/")
        if not hmac.compare_digest(origin.rstrip("/"), expected):
            raise HTTPException(status_code=403, detail="Request origin is not allowed")
        return
    parsed_origin = urlsplit(origin)
    request_host = request.headers.get("host", "").lower()
    if (
        parsed_origin.scheme not in {"http", "https"}
        or parsed_origin.path not in {"", "/"}
        or parsed_origin.query
        or parsed_origin.fragment
        or parsed_origin.username
        or parsed_origin.password
        or not request_host
        or not hmac.compare_digest(parsed_origin.netloc.lower(), request_host)
    ):
        raise HTTPException(status_code=403, detail="Request origin is not allowed")
    origin_host = parsed_origin.hostname or ""
    replit_origin = origin_host.endswith((".replit.dev", ".repl.co", ".replit.app"))
    if replit_origin and parsed_origin.scheme != "https":
        raise HTTPException(status_code=403, detail="Request origin is not allowed")
    if not replit_origin and parsed_origin.scheme != request.url.scheme:
        raise HTTPException(status_code=403, detail="Request origin is not allowed")


def require_same_origin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    _require_same_origin(request, settings)


def _attempt_key(request: Request, settings: Settings) -> str:
    client_host = request.client.host if request.client is not None else "unknown"
    return hmac.new(_secret(settings), client_host.encode("utf-8"), hashlib.sha256).hexdigest()


def _check_login_limit(db: Session, request: Request, settings: Settings, now: datetime) -> str:
    key_hash = _attempt_key(request, settings)
    if db.get_bind().dialect.name == "postgresql":
        advisory_key = int.from_bytes(bytes.fromhex(key_hash[:16]), "big", signed=True)
        db.execute(
            text("SELECT pg_advisory_xact_lock(:advisory_key)"),
            {"advisory_key": advisory_key},
        )
    attempt = db.get(LoginAttempt, key_hash)
    if attempt is None:
        attempt = LoginAttempt(key_hash=key_hash, window_started_at=now, attempt_count=0)
        db.add(attempt)
        db.flush()
    window_started_at = attempt.window_started_at
    if window_started_at.tzinfo is None:
        window_started_at = window_started_at.replace(tzinfo=UTC)
    age = (now - window_started_at).total_seconds()
    if age >= LOGIN_WINDOW_SECONDS:
        attempt.window_started_at = now
        attempt.attempt_count = 0
    if attempt.attempt_count >= LOGIN_LIMIT:
        raise HTTPException(status_code=429, detail="Too many login attempts")
    return key_hash


def _record_failed_login(db: Session, key_hash: str) -> None:
    attempt = db.get(LoginAttempt, key_hash)
    if attempt is not None:
        attempt.attempt_count += 1
        db.commit()


def _verify_owner_password(password: str, password_hash: SecretStr | None) -> bool:
    if password_hash is None:
        return False
    try:
        return password_hasher.verify(password_hash.get_secret_value(), password)
    except (InvalidHashError, VerificationError, UnicodeEncodeError):
        return False


def _owner_password_hash(db: Session, settings: Settings) -> SecretStr | None:
    credential = db.get(OwnerCredential, "owner")
    if credential is not None:
        return SecretStr(credential.password_hash)
    return settings.owner_password_hash


def _verify_setup_token(candidate: SecretStr, configured: SecretStr | None) -> bool:
    if configured is None:
        return False
    try:
        candidate_bytes = candidate.get_secret_value().encode("utf-8")
        configured_bytes = configured.get_secret_value().encode("utf-8")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(candidate_bytes, configured_bytes)


def _lock_owner_auth_state(db: Session) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": 918273646})


@router.get("/me", response_model=SessionStatus)
def current_session(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> SessionStatus:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return SessionStatus(authenticated=False, csrf_token=None)
    factory = request.app.state.session_factory
    if factory is None:
        raise HTTPException(status_code=503, detail="Service is not configured")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    with factory() as db:
        stored = db.scalar(
            select(AuthSession).where(
                AuthSession.token_hash == token_hash,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
        )
    if stored is None:
        return SessionStatus(authenticated=False, csrf_token=None)
    return SessionStatus(authenticated=True, csrf_token=_csrf_token(token, settings))


@router.get("/setup/status", response_model=OwnerSetupStatus)
def owner_setup_status(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> OwnerSetupStatus:
    if settings.owner_setup_token is None:
        return OwnerSetupStatus(setup_available=False)
    factory = request.app.state.session_factory
    if factory is None:
        raise HTTPException(status_code=503, detail="Service is not configured")
    with factory() as db:
        return OwnerSetupStatus(setup_available=db.get(OwnerCredential, "owner") is None)


@router.post(
    "/setup",
    response_model=SessionStatus,
    dependencies=[Depends(require_same_origin)],
)
def setup_owner(
    payload: OwnerSetupInput,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> SessionStatus:
    if settings.owner_setup_token is None or settings.session_secret is None:
        raise HTTPException(status_code=503, detail="Service is not configured")

    now = datetime.now(UTC)
    db.begin()
    try:
        attempt_key = _check_login_limit(db, request, settings, now)
        _lock_owner_auth_state(db)
        if db.get(OwnerCredential, "owner") is not None:
            raise HTTPException(status_code=409, detail="Owner setup is already complete")
        if not _verify_setup_token(payload.setup_token, settings.owner_setup_token):
            _record_failed_login(db, attempt_key)
            raise HTTPException(status_code=401, detail="Invalid setup credentials")
        try:
            password_hash = password_hasher.hash(payload.password.get_secret_value())
        except UnicodeEncodeError as error:
            raise HTTPException(
                status_code=422, detail="Password contains unsupported text"
            ) from error

        db.add(
            OwnerCredential(
                owner_key="owner",
                password_hash=password_hash,
                created_at=now,
            )
        )
        db.execute(
            update(AuthSession).where(AuthSession.revoked_at.is_(None)).values(revoked_at=now)
        )
        attempt = db.get(LoginAttempt, attempt_key)
        if attempt is not None:
            db.delete(attempt)
        token = secrets.token_urlsafe(32)
        db.add(
            AuthSession(
                id=str(uuid4()),
                owner_key="owner",
                token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
                created_at=now,
                expires_at=now + SESSION_TTL,
                revoked_at=None,
            )
        )
        try:
            db.commit()
        except IntegrityError as error:
            db.rollback()
            raise HTTPException(
                status_code=409, detail="Owner setup is already complete"
            ) from error
    except Exception:
        db.rollback()
        raise

    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=settings.app_env == "production" or request.url.scheme == "https",
        samesite="strict",
        max_age=int(SESSION_TTL.total_seconds()),
        path="/",
    )
    return SessionStatus(authenticated=True, csrf_token=_csrf_token(token, settings))


@router.post(
    "/login",
    response_model=SessionStatus,
    dependencies=[Depends(require_same_origin)],
)
def login_owner(
    payload: LoginInput,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> SessionStatus:
    if settings.session_secret is None:
        raise HTTPException(status_code=503, detail="Service is not configured")
    now = datetime.now(UTC)
    db.begin()
    try:
        attempt_key = _check_login_limit(db, request, settings, now)
        _lock_owner_auth_state(db)
        password_hash = _owner_password_hash(db, settings)
        if password_hash is None:
            raise HTTPException(status_code=503, detail="Service is not configured")
        if not _verify_owner_password(payload.password.get_secret_value(), password_hash):
            _record_failed_login(db, attempt_key)
            raise HTTPException(status_code=401, detail="Invalid credentials")
        attempt = db.get(LoginAttempt, attempt_key)
        if attempt is not None:
            db.delete(attempt)
        token = secrets.token_urlsafe(32)
        record = AuthSession(
            id=str(uuid4()),
            owner_key="owner",
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            created_at=now,
            expires_at=now + SESSION_TTL,
            revoked_at=None,
        )
        db.add(record)
        db.commit()
    except Exception:
        db.rollback()
        raise
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=settings.app_env == "production" or request.url.scheme == "https",
        samesite="strict",
        max_age=int(SESSION_TTL.total_seconds()),
        path="/",
    )
    return SessionStatus(authenticated=True, csrf_token=_csrf_token(token, settings))


@router.post("/logout", status_code=204, dependencies=[Depends(require_same_origin)])
def logout_owner(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    csrf_token = request.headers.get("x-csrf-token", "")
    if not token or not csrf_token:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _csrf_valid(token, csrf_token, settings):
        raise HTTPException(status_code=403, detail="Request could not be verified")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    stored = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == token_hash,
            AuthSession.revoked_at.is_(None),
        )
    )
    if stored is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    stored.revoked_at = datetime.now(UTC)
    db.commit()
    response.delete_cookie(
        key=SESSION_COOKIE,
        httponly=True,
        secure=settings.app_env == "production" or request.url.scheme == "https",
        samesite="strict",
        path="/",
    )
    response.status_code = 204
    return response
