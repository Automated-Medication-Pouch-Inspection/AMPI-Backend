from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer

from app.api.responses import PHARMACY_ACCESS_ERRORS
from app.core.auth import (
    EDGE_TOKEN_PREFIX,
    CurrentSession,
    EdgeCredentials,
    PharmacyAccess,
    SessionCookieCredentials,
    UserBearerCredentials,
    authenticate,
    require_pharmacy,
    verify_edge_token,
)
from app.core.device_status import device_status
from app.core.inspection_feed import PouchEventType, append_feed, lock_feed
from app.core.inspection_images import encode_camera_image
from app.core.patterns import PATTERN_WINDOW_SIZE, expected_count, learn_pattern
from app.db.connection import Db
from app.db.models import (
    Device,
    InspectionSession,
    Membership,
    Pouch,
    PouchImage,
    PouchStatus,
    as_utc,
    utcnow,
)
from app.schemas.inspection import (
    DeviceResponse,
    InspectionResponse,
    PouchResponse,
    ReceivePouchRequest,
    StartInspectionRequest,
)

router = APIRouter(
    prefix="/pharmacies/{pharmacy_id}", tags=["inspection"], responses=PHARMACY_ACCESS_ERRORS
)
PageSize = Annotated[int, Query(ge=1, le=100)]
PageOffset = Annotated[int, Query(ge=0)]


def find_session(
    db: Session, pharmacy_id: UUID, session_id: UUID, *, lock: bool = False
) -> InspectionSession:
    query = (
        select(InspectionSession)
        .join(Device, Device.id == InspectionSession.device_id)
        .where(InspectionSession.id == session_id, Device.pharmacy_id == pharmacy_id)
    )
    inspection = db.scalar(query.with_for_update(of=InspectionSession) if lock else query)
    if inspection is None:
        raise HTTPException(status_code=404, detail="inspection_session_not_found")
    return inspection


def require_pouch_writer(
    request: Request,
    pharmacy_id: UUID,
    session_id: UUID,
    db: Db,
    edge: EdgeCredentials,
    credentials: UserBearerCredentials,
    cookie: SessionCookieCredentials,
) -> Device | Membership:
    if edge is not None and edge.credentials.startswith(EDGE_TOKEN_PREFIX):
        device = db.scalar(
            select(Device)
            .join(InspectionSession, InspectionSession.device_id == Device.id)
            .where(Device.pharmacy_id == pharmacy_id, InspectionSession.id == session_id)
        )
        return verify_edge_token(device, edge)
    return require_pharmacy(pharmacy_id, authenticate(request, credentials, cookie, db), db)


PouchWriter = Annotated[Device | Membership, Depends(require_pouch_writer)]


def mark_closed(db: Session, inspection: InspectionSession) -> list[Pouch]:
    inspection.ended_at = utcnow()
    if inspection.pattern is not None:
        return []
    return list(
        db.scalars(
            update(Pouch)
            .where(Pouch.session_id == inspection.id, Pouch.status == PouchStatus.LEARNING)
            .values(status=PouchStatus.PATTERN_UNCONFIRMED)
            .returning(Pouch)
        )
    )


def classify_pouch(pouch: Pouch, pattern: list[int] | None) -> None:
    pouch.expected_count = expected_count(pattern, pouch.sequence_number) if pattern else None
    if pouch.detected_count is None:
        pouch.status = PouchStatus.UNREADABLE
    elif pouch.expected_count is None:
        pouch.status = PouchStatus.LEARNING
    elif pouch.detected_count == pouch.expected_count:
        pouch.status = PouchStatus.MATCH
    else:
        pouch.status = PouchStatus.ANOMALY


def same_captures(db: Session, pouch_id: UUID, captures: list[PouchImage]) -> bool:
    stored = list(
        db.scalars(
            select(PouchImage)
            .where(PouchImage.pouch_id == pouch_id)
            .options(undefer(PouchImage.content))
            .order_by(PouchImage.view)
        )
    )
    return len(stored) == len(captures) and all(
        (saved.view, saved.masking_status, saved.detected_count, saved.detections, saved.content)
        == (sent.view, sent.masking_status, sent.detected_count, sent.detections, sent.content)
        for saved, sent in zip(stored, captures, strict=True)
    )


@router.get(
    "/devices",
    response_model=list[DeviceResponse],
    summary="등록 장비 목록",
    description="선택 약국의 장비 ID와 이름을 반환합니다. 현재 검수 세션은 스냅샷에서 조회합니다.",
)
def list_devices(access: PharmacyAccess, db: Db) -> list[Device]:
    return list(
        db.scalars(
            select(Device).where(Device.pharmacy_id == access.pharmacy_id).order_by(Device.name)
        )
    )


@router.post(
    "/devices/{device_id}/inspection-sessions",
    response_model=InspectionResponse,
    status_code=201,
    summary="장비의 새 검수 세션 시작",
    description=(
        "브라우저나 장비가 새 session_id(UUID)를 보내 검수 세션을 시작합니다. "
        "같은 장비의 기존 활성 세션은 종료됩니다. "
        "같은 장비·세션 ID를 재요청하면 기존 세션을 반환합니다."
    ),
    responses={
        200: {"model": InspectionResponse, "description": "이미 시작한 동일 세션"},
        409: {"description": "세션 ID가 이미 쓰였거나 검수 세션이 충돌했습니다."},
    },
)
def start_inspection(
    device_id: UUID,
    body: StartInspectionRequest,
    access: PharmacyAccess,
    authentication: CurrentSession,
    response: Response,
    db: Db,
) -> InspectionSession:
    pharmacy = lock_feed(db, access.pharmacy_id)
    device = db.scalar(
        select(Device)
        .where(Device.id == device_id, Device.pharmacy_id == access.pharmacy_id)
        .with_for_update()
    )
    if device is None:
        raise HTTPException(status_code=404, detail="device_not_found")

    existing = db.get(InspectionSession, body.session_id)
    if existing is not None:
        if existing.device_id != device.id:
            raise HTTPException(status_code=409, detail="session_id_already_used")
        response.status_code = 200
        return existing

    active = db.scalar(
        select(InspectionSession)
        .where(InspectionSession.device_id == device.id, InspectionSession.ended_at.is_(None))
        .with_for_update()
    )
    updated = mark_closed(db, active) if active is not None else []
    if active is not None:
        db.flush()
    inspection = InspectionSession(
        id=body.session_id, device_id=device.id, started_by=authentication.account.id
    )
    db.add(inspection)
    try:
        append_feed(
            db,
            pharmacy,
            changes=[("inspection.updated", pouch) for pouch in updated],
            sessions=[active, inspection] if active is not None else [inspection],
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="inspection_session_conflict") from error
    return inspection


@router.get("/inspection-sessions/{session_id}", response_model=InspectionResponse)
def get_inspection(session_id: UUID, access: PharmacyAccess, db: Db) -> InspectionSession:
    return find_session(db, access.pharmacy_id, session_id)


@router.get("/inspection-sessions", response_model=list[InspectionResponse])
def list_inspections(
    access: PharmacyAccess,
    db: Db,
    device_id: UUID | None = None,
    limit: PageSize = 50,
    offset: PageOffset = 0,
) -> list[InspectionSession]:
    query = (
        select(InspectionSession)
        .join(Device, Device.id == InspectionSession.device_id)
        .where(Device.pharmacy_id == access.pharmacy_id)
    )
    if device_id is not None:
        query = query.where(InspectionSession.device_id == device_id)
    return list(
        db.scalars(
            query.order_by(InspectionSession.started_at.desc(), InspectionSession.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )


@router.post("/inspection-sessions/{session_id}/close", response_model=InspectionResponse)
def close_inspection(session_id: UUID, access: PharmacyAccess, db: Db) -> InspectionSession:
    pharmacy = lock_feed(db, access.pharmacy_id)
    inspection = find_session(db, access.pharmacy_id, session_id, lock=True)
    if inspection.ended_at is None:
        updated = mark_closed(db, inspection)
        append_feed(
            db,
            pharmacy,
            changes=[("inspection.updated", pouch) for pouch in updated],
            sessions=[inspection],
        )
        db.commit()
    return inspection


@router.post(
    "/inspection-sessions/{session_id}/pouches",
    response_model=PouchResponse,
    status_code=201,
    summary="영상 또는 장비의 포지 검출 결과 등록",
    description=(
        "포지 실제 순번과 검출 수량을 기록합니다. 수량을 판독할 수 없으면 null을 보냅니다. "
        "`captures`에 같은 포지의 상·하단 결과를 함께 보낼 수 있습니다. 두 수량이 다르면 "
        "`camera_count_mismatch` 사유로 판독 불가 처리합니다. 마스킹이 완료된 이미지만 보냅니다. "
        "계정 인증이나 세션 장비의 Edge 토큰으로 등록합니다. "
        "같은 세션·순번에 같은 결과를 재전송하면 기존 포지를 반환합니다."
    ),
    responses={
        200: {"model": PouchResponse, "description": "동일한 포지 결과가 이미 등록됨"},
        404: {"description": "검수 세션을 찾을 수 없음"},
        409: {"description": "요청 충돌, 닫힌 검수 세션, Edge 연결 또는 마스킹 사용 불가"},
        422: {
            "description": "요청 형식, 이미지 형식 또는 이미지 크기가 올바르지 않습니다.",
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                            {"$ref": "#/components/schemas/ErrorDetail"},
                        ]
                    },
                    "example": {"detail": "invalid_capture_image"},
                }
            },
        },
    },
)
def receive_pouch(
    session_id: UUID,
    body: ReceivePouchRequest,
    access: PouchWriter,
    response: Response,
    db: Db,
    edge: EdgeCredentials,
) -> Pouch:
    counts = {
        capture.detected_count for capture in body.captures if capture.detected_count is not None
    }
    mismatched = len(counts) > 1
    detected_count = None if mismatched else body.detected_count
    unreadable_reason = "camera_count_mismatch" if mismatched else None
    captured_at = as_utc(body.captured_at) if body.captured_at is not None else None
    captures = [
        PouchImage(
            view=capture.view,
            masking_status=capture.masking_status,
            detected_count=capture.detected_count,
            detections=[detection.model_dump() for detection in capture.detections],
            content=(
                encode_camera_image(capture.image_base64)
                if capture.image_base64 is not None
                else None
            ),
        )
        for capture in sorted(body.captures, key=lambda capture: capture.view)
    ]
    pharmacy = lock_feed(db, access.pharmacy_id)
    if isinstance(access, Device):
        db.refresh(access)
        verify_edge_token(access, edge)
    inspection = find_session(db, access.pharmacy_id, session_id, lock=True)
    existing = db.scalar(
        select(Pouch).where(
            Pouch.session_id == session_id, Pouch.sequence_number == body.sequence_number
        )
    )
    if existing is not None:
        if existing.detected_count != detected_count:
            raise HTTPException(status_code=409, detail="pouch_sequence_conflict")
        if captured_at is not None and (
            existing.captured_at is None or captured_at != as_utc(existing.captured_at)
        ):
            raise HTTPException(status_code=409, detail="pouch_capture_conflict")
        if captures and (
            existing.unreadable_reason != unreadable_reason
            or not same_captures(db, existing.id, captures)
        ):
            raise HTTPException(status_code=409, detail="pouch_capture_conflict")
        response.status_code = 200
        return existing
    if inspection.ended_at is not None:
        raise HTTPException(status_code=409, detail="inspection_session_closed")
    if isinstance(access, Device):
        status = device_status(access, utcnow())
        if status.connection != "online":
            raise HTTPException(status_code=409, detail="edge_device_unavailable")
        if status.masking_status != "ok" and any(
            capture.content is not None for capture in captures
        ):
            raise HTTPException(status_code=409, detail="edge_masking_unavailable")

    pouch = Pouch(
        session_id=session_id,
        sequence_number=body.sequence_number,
        detected_count=detected_count,
        unreadable_reason=unreadable_reason,
        captured_at=captured_at,
    )
    classify_pouch(pouch, inspection.pattern)
    db.add(pouch)
    if captures:
        db.flush()
        for capture in captures:
            capture.pouch_id = pouch.id
        db.add_all(captures)
    changes: list[tuple[PouchEventType, Pouch]] = [("inspection.created", pouch)]
    sessions = []

    if inspection.pattern is None:
        observations = db.execute(
            select(Pouch.sequence_number, Pouch.detected_count)
            .where(Pouch.session_id == session_id)
            .order_by(Pouch.sequence_number.desc())
            .limit(PATTERN_WINDOW_SIZE)
        ).all()
        window = [(row.sequence_number, row.detected_count) for row in reversed(observations)]
        pattern = learn_pattern(window)
        if pattern is not None:
            inspection.pattern = pattern
            inspection.pattern_confirmed_at = utcnow()
            sessions.append(inspection)
            for recorded in db.scalars(
                select(Pouch).where(Pouch.session_id == session_id).order_by(Pouch.sequence_number)
            ):
                classify_pouch(recorded, pattern)
                if recorded.id != pouch.id:
                    changes.append(("inspection.updated", recorded))

    append_feed(db, pharmacy, changes=changes, sessions=sessions)
    db.commit()
    return pouch


@router.get("/inspection-sessions/{session_id}/pouches", response_model=list[PouchResponse])
def list_session_pouches(
    session_id: UUID, access: PharmacyAccess, db: Db, limit: PageSize = 50, offset: PageOffset = 0
) -> list[Pouch]:
    find_session(db, access.pharmacy_id, session_id)
    return list(
        db.scalars(
            select(Pouch)
            .where(Pouch.session_id == session_id)
            .order_by(Pouch.sequence_number)
            .limit(limit)
            .offset(offset)
        )
    )
