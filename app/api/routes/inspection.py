from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import CurrentSession, PharmacyAccess
from app.core.patterns import PATTERN_WINDOW_SIZE, expected_count, learn_pattern
from app.db.connection import Db
from app.db.models import Device, InspectionSession, Pouch, PouchStatus, utcnow
from app.schemas.inspection import (
    DeviceResponse,
    InspectionResponse,
    PouchResponse,
    ReceivePouchRequest,
    StartInspectionRequest,
)

router = APIRouter(prefix="/pharmacies/{pharmacy_id}", tags=["inspection"])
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


def mark_closed(db: Session, inspection: InspectionSession) -> None:
    inspection.ended_at = utcnow()
    if inspection.pattern is None:
        db.execute(
            update(Pouch)
            .where(Pouch.session_id == inspection.id, Pouch.status == PouchStatus.LEARNING)
            .values(status=PouchStatus.PATTERN_UNCONFIRMED)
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


@router.get("/devices", response_model=list[DeviceResponse])
def list_devices(access: PharmacyAccess, db: Db) -> list[Device]:
    return list(
        db.scalars(
            select(Device).where(Device.pharmacy_id == access.pharmacy_id).order_by(Device.name)
        )
    )


@router.post(
    "/devices/{device_id}/inspection-sessions", response_model=InspectionResponse, status_code=201
)
def start_inspection(
    device_id: UUID,
    body: StartInspectionRequest,
    access: PharmacyAccess,
    authentication: CurrentSession,
    response: Response,
    db: Db,
) -> InspectionSession:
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
    if active is not None:
        mark_closed(db, active)
        db.flush()
    inspection = InspectionSession(
        id=body.session_id, device_id=device.id, started_by=authentication.account.id
    )
    db.add(inspection)
    try:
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
    inspection = find_session(db, access.pharmacy_id, session_id, lock=True)
    if inspection.ended_at is None:
        mark_closed(db, inspection)
        db.commit()
    return inspection


@router.post(
    "/inspection-sessions/{session_id}/pouches", response_model=PouchResponse, status_code=201
)
def receive_pouch(
    session_id: UUID, body: ReceivePouchRequest, access: PharmacyAccess, response: Response, db: Db
) -> Pouch:
    inspection = find_session(db, access.pharmacy_id, session_id, lock=True)
    existing = db.scalar(
        select(Pouch).where(
            Pouch.session_id == session_id, Pouch.sequence_number == body.sequence_number
        )
    )
    if existing is not None:
        if existing.detected_count != body.detected_count:
            raise HTTPException(status_code=409, detail="pouch_sequence_conflict")
        response.status_code = 200
        return existing
    if inspection.ended_at is not None:
        raise HTTPException(status_code=409, detail="inspection_session_closed")

    pouch = Pouch(
        session_id=session_id,
        sequence_number=body.sequence_number,
        detected_count=body.detected_count,
    )
    classify_pouch(pouch, inspection.pattern)
    db.add(pouch)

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
            for recorded in db.scalars(select(Pouch).where(Pouch.session_id == session_id)):
                classify_pouch(recorded, pattern)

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
