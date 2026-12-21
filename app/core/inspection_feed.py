from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import Select, and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.core.device_status import HEARTBEAT_TIMEOUT, device_masking_status, device_status
from app.db.models import (
    Account,
    Device,
    InspectionFeedEvent,
    InspectionSession,
    Pharmacy,
    Pouch,
    PouchImage,
    PouchReview,
    PouchStatus,
    ReviewDecision,
    as_utc,
    pouch_capture_time,
    utcnow,
)
from app.schemas.devices import DeviceStatus
from app.schemas.inspection_feed import (
    DeviceInspectionCounts,
    FeedCameraImage,
    FeedDeviceEvent,
    FeedImage,
    FeedInspection,
    FeedJudgment,
    FeedMaskingEvent,
    FeedPouchEvent,
    FeedSession,
    FeedSessionEvent,
    FeedSummary,
    FeedUnconfirmedPage,
    InspectionCounts,
)

KOREA = ZoneInfo("Asia/Seoul")
REVIEWABLE = (PouchStatus.ANOMALY, PouchStatus.UNREADABLE, PouchStatus.PATTERN_UNCONFIRMED)
UNCONFIRMED = and_(Pouch.status.in_(REVIEWABLE), Pouch.reviewed_at.is_(None))
AI_RESULTS = {
    PouchStatus.MATCH: "match",
    PouchStatus.ANOMALY: "suspected",
    PouchStatus.UNREADABLE: "unreadable",
}
REVIEW_DECISIONS = {
    ReviewDecision.CONFIRMED_ERROR: "error",
    ReviewDecision.FALSE_ALARM: "false-positive",
    ReviewDecision.UNVERIFIABLE: "unverifiable",
}

type PouchEventType = Literal["inspection.created", "inspection.updated", "inspection.judged"]


def lock_feed(db: Session, pharmacy_id: UUID) -> Pharmacy:
    # All writers acquire this lock first. A cursor cannot become visible before earlier events.
    pharmacy = db.scalar(select(Pharmacy).where(Pharmacy.id == pharmacy_id).with_for_update())
    if pharmacy is None:
        raise HTTPException(status_code=404, detail="pharmacy_not_found")
    return pharmacy


def pharmacy_pouches(pharmacy_id: UUID) -> Select[tuple[Pouch]]:
    return (
        select(Pouch)
        .join(InspectionSession, InspectionSession.id == Pouch.session_id)
        .join(Device, Device.id == InspectionSession.device_id)
        .where(Device.pharmacy_id == pharmacy_id)
    )


def count_unconfirmed(db: Session, pharmacy_id: UUID) -> int:
    return (
        db.scalar(pharmacy_pouches(pharmacy_id).where(UNCONFIRMED).with_only_columns(func.count()))
        or 0
    )


def korean_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, KOREA).astimezone(UTC)


def read_summary(db: Session, pharmacy_id: UUID, now: datetime) -> FeedSummary:
    day = now.astimezone(KOREA).date()
    today = and_(
        pouch_capture_time >= korean_midnight(day),
        pouch_capture_time < korean_midnight(day + timedelta(days=1)),
    )
    rows = db.execute(
        select(
            Device.id.label("device_id"),
            func.count(Pouch.id).filter(today).label("today_count"),
            func.count(Pouch.id)
            .filter(today, Pouch.status == PouchStatus.ANOMALY)
            .label("today_suspected_count"),
            func.count(Pouch.id).filter(UNCONFIRMED).label("unconfirmed_count"),
            func.count(Pouch.id)
            .filter(UNCONFIRMED, Pouch.status == PouchStatus.UNREADABLE)
            .label("unconfirmed_unreadable_count"),
        )
        .outerjoin(InspectionSession, InspectionSession.device_id == Device.id)
        .outerjoin(Pouch, and_(Pouch.session_id == InspectionSession.id, or_(today, UNCONFIRMED)))
        .where(Device.pharmacy_id == pharmacy_id)
        .group_by(Device.id, Device.name)
        .order_by(Device.name, Device.id)
    ).mappings()
    devices = [DeviceInspectionCounts.model_validate(row) for row in rows]
    return FeedSummary(
        day=day,
        pharmacy=InspectionCounts(
            today_count=sum(device.today_count for device in devices),
            today_suspected_count=sum(device.today_suspected_count for device in devices),
            unconfirmed_count=sum(device.unconfirmed_count for device in devices),
            unconfirmed_unreadable_count=sum(
                device.unconfirmed_unreadable_count for device in devices
            ),
        ),
        devices=devices,
    )


def read_unconfirmed(
    db: Session,
    pharmacy_id: UUID,
    *,
    limit: int,
    device_id: UUID | None = None,
    after_id: UUID | None = None,
) -> FeedUnconfirmedPage:
    scoped = pharmacy_pouches(pharmacy_id)
    if device_id is not None:
        scoped = scoped.where(Device.id == device_id)
    query = scoped.where(UNCONFIRMED).with_only_columns(Pouch.id)
    if after_id is not None:
        captured_at = db.scalar(
            scoped.where(Pouch.id == after_id).with_only_columns(pouch_capture_time)
        )
        if captured_at is None:
            raise HTTPException(status_code=404, detail="unconfirmed_cursor_not_found")
        query = query.where(tuple_(pouch_capture_time, Pouch.id) < (as_utc(captured_at), after_id))
    pouch_ids = list(
        db.scalars(query.order_by(pouch_capture_time.desc(), Pouch.id.desc()).limit(limit + 1))
    )
    if not pouch_ids:
        return FeedUnconfirmedPage(items=[], next_after_id=None)
    page_ids = pouch_ids[:limit]
    items = {item.id: item for item in read_inspections(db, pharmacy_id, pouch_ids=page_ids)}
    return FeedUnconfirmedPage(
        items=[items[pouch_id] for pouch_id in page_ids],
        next_after_id=page_ids[-1] if len(pouch_ids) > limit else None,
    )


def session_summary(session: InspectionSession) -> FeedSession:
    if session.ended_at is not None:
        status = "waiting-capture"
    elif session.pattern is None:
        status = "pattern-missing"
    else:
        status = "inspecting"
    return FeedSession(
        session_no=str(session.id),
        status=status,
        since=as_utc(session.ended_at or session.pattern_confirmed_at or session.started_at),
        pattern=session.pattern,
    )


def read_inspections(
    db: Session,
    pharmacy_id: UUID,
    *,
    pouch_ids: Sequence[UUID] | None = None,
    limit: int = 50,
) -> list[FeedInspection]:
    query = pharmacy_pouches(pharmacy_id).add_columns(Device)
    if pouch_ids is None:
        query = query.order_by(pouch_capture_time.desc(), Pouch.id.desc()).limit(limit)
    else:
        query = query.where(Pouch.id.in_(pouch_ids))

    rows = db.execute(query).all()
    pouches = [pouch.id for pouch, _ in rows]
    now = utcnow()
    device_masks = {
        pouch.id: "ok" if device.edge_token_hash is None else device_masking_status(device, now)
        for pouch, device in rows
    }
    judgments: dict[UUID, list[FeedJudgment]] = defaultdict(list)
    images: dict[UUID, list[FeedCameraImage]] = defaultdict(list)
    if pouches:
        for review, reviewer_name in db.execute(
            select(PouchReview, Account.display_name)
            .join(Account, Account.id == PouchReview.reviewer_id)
            .where(PouchReview.pouch_id.in_(pouches))
            .order_by(PouchReview.created_at, PouchReview.id)
        ):
            judgments[review.pouch_id].append(
                FeedJudgment(
                    decision=REVIEW_DECISIONS[review.decision],
                    error_type=review.error_type,
                    memo=review.note or "",
                    action_done=review.action_completed,
                    action_done_at=as_utc(review.created_at) if review.action_completed else None,
                    judged_by=reviewer_name,
                    judged_at=as_utc(review.created_at),
                )
            )
        for capture in db.scalars(
            select(PouchImage)
            .where(PouchImage.pouch_id.in_(pouches))
            .order_by(PouchImage.view != "top")
        ):
            url = None
            device_mask = device_masks[capture.pouch_id]
            if capture.masking_status == "ok" and device_mask == "ok":
                url = (
                    f"/api/v1/pharmacies/{pharmacy_id}/inspections/{capture.pouch_id}"
                    f"/images/{capture.view}"
                )
            images[capture.pouch_id].append(
                FeedCameraImage(
                    view=capture.view,
                    url=url,
                    masking_status=capture.masking_status if device_mask == "ok" else device_mask,
                    detected_count=capture.detected_count,
                    detections=capture.detections if url is not None else [],
                )
            )

    inspections = []
    for pouch, device in rows:
        history = judgments[pouch.id]
        captures = images[pouch.id]
        representative = next((image for image in captures if image.url), None)
        if representative is None and captures:
            representative = captures[0]
        inspections.append(
            FeedInspection(
                id=pouch.id,
                device_id=device.id,
                device_name=device.name,
                session_id=pouch.session_id,
                sequence_number=pouch.sequence_number,
                sequence_no=f"#{pouch.sequence_number:04d}",
                captured_at=as_utc(pouch.captured_at or pouch.received_at),
                expected_count=pouch.expected_count,
                detected_count=pouch.detected_count,
                ai_result=AI_RESULTS.get(pouch.status),
                status=pouch.status,
                unreadable_reason=pouch.unreadable_reason,
                image=(
                    FeedImage(url=representative.url, masking_status=representative.masking_status)
                    if representative is not None
                    else FeedImage()
                ),
                detections=representative.detections if representative is not None else [],
                images=captures,
                judgment=history[-1] if history else None,
                judgment_history=history[:-1],
                version=len(history),
            )
        )
    return inspections


def persist_event(
    db: Session,
    pharmacy: Pharmacy,
    event: FeedPouchEvent | FeedSessionEvent | FeedDeviceEvent | FeedMaskingEvent,
) -> None:
    pharmacy.inspection_seq = event.seq
    db.add(
        InspectionFeedEvent(
            pharmacy_id=pharmacy.id,
            seq=event.seq,
            payload=event.model_dump(mode="json", by_alias=True),
        )
    )


def append_device_events(
    db: Session,
    pharmacy: Pharmacy,
    device: Device,
    previous: DeviceStatus,
    current: DeviceStatus,
    occurred_at: datetime,
    *,
    details_changed: bool = False,
) -> None:
    changed = (
        previous.components != current.components
        or previous.offline_since != current.offline_since
        or details_changed
    )
    masking_changed = previous.masking_status != current.masking_status
    if not changed and not masking_changed:
        return
    unconfirmed_count = count_unconfirmed(db, pharmacy.id)
    if changed:
        persist_event(
            db,
            pharmacy,
            FeedDeviceEvent(
                seq=pharmacy.inspection_seq + 1,
                occurred_at=occurred_at,
                unconfirmed_count=unconfirmed_count,
                device_id=device.id,
                components=current.components,
                device_status=current,
            ),
        )
    if masking_changed:
        persist_event(
            db,
            pharmacy,
            FeedMaskingEvent(
                seq=pharmacy.inspection_seq + 1,
                occurred_at=occurred_at,
                unconfirmed_count=unconfirmed_count,
                device_id=device.id,
                status=current.masking_status,
            ),
        )


def due_heartbeats(pharmacy_id: UUID, now: datetime) -> Select[tuple[Device]]:
    return select(Device).where(
        Device.pharmacy_id == pharmacy_id,
        Device.heartbeat_at <= now - HEARTBEAT_TIMEOUT,
        Device.heartbeat_expired_at.is_(None),
    )


def expire_heartbeats(db: Session, pharmacy: Pharmacy, now: datetime) -> bool:
    expired = list(
        db.scalars(
            due_heartbeats(pharmacy.id, now)
            .order_by(Device.heartbeat_at, Device.id)
            .execution_options(populate_existing=True)
        )
    )
    for device in expired:
        deadline = as_utc(device.heartbeat_at) + HEARTBEAT_TIMEOUT
        previous = device_status(device, deadline - timedelta(microseconds=1))
        device.heartbeat_expired_at = deadline
        if device.offline_since is None:
            device.offline_since = deadline
        current = device_status(device, now)
        append_device_events(db, pharmacy, device, previous, current, deadline)
    return bool(expired)


def append_feed(
    db: Session,
    pharmacy: Pharmacy,
    *,
    changes: Sequence[tuple[PouchEventType, Pouch]] = (),
    sessions: Sequence[InspectionSession] = (),
) -> None:
    db.flush()
    current_count = count_unconfirmed(db, pharmacy.id)
    occurred_at = utcnow()
    inspections = (
        {
            item.id: item
            for item in read_inspections(
                db, pharmacy.id, pouch_ids=[pouch.id for _, pouch in changes]
            )
        }
        if changes
        else {}
    )

    for kind, pouch in changes:
        persist_event(
            db,
            pharmacy,
            FeedPouchEvent(
                type=kind,
                seq=pharmacy.inspection_seq + 1,
                occurred_at=occurred_at,
                unconfirmed_count=current_count,
                inspection=inspections[pouch.id],
            ),
        )
    for session in sessions:
        persist_event(
            db,
            pharmacy,
            FeedSessionEvent(
                seq=pharmacy.inspection_seq + 1,
                occurred_at=occurred_at,
                unconfirmed_count=current_count,
                device_id=session.device_id,
                **session_summary(session).model_dump(),
            ),
        )
