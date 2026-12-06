from datetime import timedelta
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.auth import (
    SESSION_COOKIE,
    SESSION_COOKIE_PATH,
    CurrentSession,
    digest_token,
    dummy_password_hash,
    password_hasher,
    require_browser_origin,
    secure_session_cookie,
    unauthorized,
)
from app.db.connection import Db
from app.db.models import Account, LoginSession, Membership, Pharmacy, Role, utcnow
from app.schemas.auth import (
    AccountResponse,
    LoginRequest,
    LoginResponse,
    PharmacyResponse,
    SelectPharmacyRequest,
    SessionResponse,
    SessionUser,
)

router = APIRouter(tags=["authentication"])


def verify_login(body: LoginRequest, db: Session) -> Account:
    password = body.password.get_secret_value()
    if not password or len(password) > 1024:
        raise unauthorized("invalid_credentials")
    account = db.scalar(select(Account).where(Account.email == body.email.lower()))
    dummy_hash = dummy_password_hash()
    active_account = account if account is not None and account.is_active else None
    password_hash = active_account.password_hash if active_account is not None else dummy_hash
    if not password_hasher.verify(password, password_hash) or active_account is None:
        raise unauthorized("invalid_credentials")
    return active_account


def new_session(
    account: Account, request: Request, selected_pharmacy_id: UUID | None = None
) -> tuple[str, LoginSession]:
    token = token_urlsafe(32)
    expires_at = utcnow() + timedelta(seconds=request.app.state.settings.session_ttl_seconds)
    return token, LoginSession(
        token_hash=digest_token(token),
        account_id=account.id,
        expires_at=expires_at,
        selected_pharmacy_id=selected_pharmacy_id,
    )


def account_pharmacies(account_id: UUID, db: Session) -> list[PharmacyResponse]:
    rows = db.execute(
        select(Pharmacy.id, Pharmacy.name, Membership.role)
        .join(Membership, Membership.pharmacy_id == Pharmacy.id)
        .where(Membership.account_id == account_id)
        .order_by(Pharmacy.name, Pharmacy.id)
    )
    return [PharmacyResponse(id=row.id, name=row.name, role=row.role) for row in rows]


def describe_session(
    account: Account, pharmacies: list[PharmacyResponse], selected_id: UUID | None
) -> SessionResponse:
    selected = next((pharmacy for pharmacy in pharmacies if pharmacy.id == selected_id), None)
    return SessionResponse(
        user=SessionUser(
            id=account.id,
            name=account.display_name,
            email=account.email,
            role=selected.role if selected else Role.PHARMACIST,
        ),
        pharmacies=pharmacies,
        pharmacy=selected,
    )


@router.post("/auth/login", response_model=LoginResponse, summary="Bearer 토큰 발급")
def login(body: LoginRequest, request: Request, response: Response, db: Db) -> LoginResponse:
    account = verify_login(body, db)
    token, session = new_session(account, request)
    db.add(session)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(
        access_token=token,
        expires_at=session.expires_at,
        account=AccountResponse.model_validate(account),
    )


@router.post(
    "/auth/session",
    response_model=SessionResponse,
    summary="브라우저 로그인",
    responses={
        401: {"description": "로그인 정보 불일치"},
        403: {"description": "허용하지 않은 출처"},
    },
)
def start_browser_session(
    body: LoginRequest, request: Request, response: Response, db: Db
) -> SessionResponse:
    require_browser_origin(request)
    account = verify_login(body, db)
    pharmacies = account_pharmacies(account.id, db)
    selected_id = pharmacies[0].id if len(pharmacies) == 1 else None
    token, session = new_session(account, request, selected_id)
    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == digest_token(old_token)))
    db.add(session)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=request.app.state.settings.session_ttl_seconds,
        path=SESSION_COOKIE_PATH,
        secure=secure_session_cookie(request),
        httponly=True,
        samesite="lax",
    )
    return describe_session(account, pharmacies, selected_id)


@router.get(
    "/auth/session",
    response_model=SessionResponse,
    summary="로그인 세션 복원",
    responses={401: {"description": "세션 없음 또는 만료"}},
)
def get_session(authentication: CurrentSession, response: Response, db: Db) -> SessionResponse:
    response.headers["Cache-Control"] = "no-store"
    return describe_session(
        authentication.account,
        account_pharmacies(authentication.account.id, db),
        authentication.login_session.selected_pharmacy_id,
    )


@router.put(
    "/auth/session/pharmacy",
    response_model=SessionResponse,
    summary="검수할 약국 선택",
    responses={401: {"description": "세션 없음 또는 만료"}, 403: {"description": "선택 권한 없음"}},
)
def select_pharmacy(
    body: SelectPharmacyRequest, authentication: CurrentSession, response: Response, db: Db
) -> SessionResponse:
    pharmacies = account_pharmacies(authentication.account.id, db)
    if all(pharmacy.id != body.pharmacy_id for pharmacy in pharmacies):
        raise HTTPException(status_code=403, detail="pharmacy_access_denied")
    changed_session = db.scalar(
        update(LoginSession)
        .where(
            LoginSession.token_hash == authentication.login_session.token_hash,
            LoginSession.expires_at > utcnow(),
        )
        .values(selected_pharmacy_id=body.pharmacy_id)
        .returning(LoginSession.token_hash)
        .execution_options(synchronize_session=False)
    )
    if changed_session is None:
        raise unauthorized()
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return describe_session(authentication.account, pharmacies, body.pharmacy_id)


@router.post("/auth/logout", status_code=204)
def logout(authentication: CurrentSession, request: Request, db: Db) -> Response:
    db.delete(authentication.login_session)
    db.commit()
    response = Response(status_code=204)
    if authentication.via_cookie:
        response.delete_cookie(
            SESSION_COOKIE,
            path=SESSION_COOKIE_PATH,
            secure=secure_session_cookie(request),
            httponly=True,
            samesite="lax",
        )
    return response


@router.get("/auth/me", response_model=AccountResponse)
def get_account(authentication: CurrentSession) -> Account:
    return authentication.account


@router.get("/pharmacies", response_model=list[PharmacyResponse])
def list_pharmacies(authentication: CurrentSession, db: Db) -> list[PharmacyResponse]:
    return account_pharmacies(authentication.account.id, db)
