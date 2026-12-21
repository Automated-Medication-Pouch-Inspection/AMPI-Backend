from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from sqlalchemy import select

from app.db.connection import Db
from app.db.models import Account, Device, LoginSession, Membership, utcnow

password_hasher = PasswordHash.recommended()
bearer = HTTPBearer(auto_error=False)
edge_bearer = HTTPBearer(scheme_name="EdgeBearer", auto_error=False)
EDGE_TOKEN_PREFIX = "ampi_edge_"
SESSION_COOKIE = "ampi_session"
SESSION_COOKIE_PATH = "/api/v1"
session_cookie = APIKeyCookie(name=SESSION_COOKIE, auto_error=False)


def unauthorized(detail: str = "authentication_required") -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
    )


def require_browser_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    trusted_origins = request.app.state.settings.cors_origins
    own_origin = f"{request.url.scheme}://{request.url.netloc}"
    if origin != own_origin and origin not in trusted_origins:
        raise HTTPException(status_code=403, detail="untrusted_origin")


def secure_session_cookie(request: Request) -> bool:
    return request.url.scheme == "https" or request.app.state.settings.environment == "production"


@lru_cache(maxsize=1)
def dummy_password_hash() -> str:
    return password_hasher.hash(token_urlsafe(32))


def digest_token(token: str) -> str:
    return sha256(token.encode()).hexdigest()


EdgeCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(edge_bearer)]
UserBearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
SessionCookieCredentials = Annotated[str | None, Depends(session_cookie)]


def verify_edge_token(
    device: Device | None, credentials: HTTPAuthorizationCredentials | None
) -> Device:
    token = credentials.credentials if credentials is not None else ""
    if (
        device is None
        or not token.startswith(EDGE_TOKEN_PREFIX)
        or len(token) != len(EDGE_TOKEN_PREFIX) + 43
        or not compare_digest(device.edge_token_hash or "", digest_token(token))
    ):
        raise unauthorized("edge_authentication_required")
    return device


@dataclass(frozen=True)
class AuthenticatedSession:
    account: Account
    login_session: LoginSession
    via_cookie: bool


def authenticate(
    request: Request,
    credentials: UserBearerCredentials,
    cookie: SessionCookieCredentials,
    db: Db,
) -> AuthenticatedSession:
    via_cookie = "authorization" not in request.headers
    token = cookie if via_cookie else (credentials.credentials if credentials else None)
    if token is None or len(token) != 43:
        raise unauthorized()
    if via_cookie and request.method not in {"GET", "HEAD", "OPTIONS"}:
        require_browser_origin(request)
    row = db.execute(
        select(Account, LoginSession)
        .join(LoginSession, LoginSession.account_id == Account.id)
        .where(
            LoginSession.token_hash == digest_token(token),
            LoginSession.expires_at > utcnow(),
            Account.is_active.is_(True),
        )
    ).one_or_none()
    if row is None:
        raise unauthorized()
    return AuthenticatedSession(account=row[0], login_session=row[1], via_cookie=via_cookie)


CurrentSession = Annotated[AuthenticatedSession, Depends(authenticate)]


def require_pharmacy(pharmacy_id: UUID, authentication: CurrentSession, db: Db) -> Membership:
    membership = db.get(Membership, (authentication.account.id, pharmacy_id))
    if membership is None:
        raise HTTPException(status_code=404, detail="pharmacy_not_found")
    if (
        authentication.via_cookie
        and authentication.login_session.selected_pharmacy_id != pharmacy_id
    ):
        raise HTTPException(status_code=403, detail="pharmacy_not_selected")
    return membership


PharmacyAccess = Annotated[Membership, Depends(require_pharmacy)]
