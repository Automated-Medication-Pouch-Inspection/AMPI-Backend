from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    Account,
    Device,
    InspectionFeedEvent,
    InspectionSession,
    Pharmacy,
    Pouch,
    PouchReview,
    PouchStatus,
    ReviewDecision,
    utcnow,
)
from app.schemas.inspection_feed import (
    FeedInspection,
    FeedJudgment,
    FeedPouchEvent,
    FeedSession,
    FeedSessionEvent,
)

REVIEWABLE = (PouchStatus.ANOMALY, PouchStatus.UNREADABLE, PouchStatus.PATTERN_UNCONFIRMED)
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
        db.scalar(
            pharmacy_pouches(pharmacy_id)
            .where(Pouch.status.in_(REVIEWABLE), Pouch.reviewed_at.is_(None))
            .with_only_columns(func.count())
        )
        or 0
    )


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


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
        query = query.order_by(Pouch.received_at.desc(), Pouch.id.desc()).limit(limit)
    else:
        query = query.where(Pouch.id.in_(pouch_ids))

    rows = db.execute(query).all()
    pouches = [pouch.id for pouch, _ in rows]
    judgments: dict[UUID, list[FeedJudgment]] = defaultdict(list)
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

    inspections = []
    for pouch, device in rows:
        history = judgments[pouch.id]
        inspections.append(
            FeedInspection(
                id=pouch.id,
                device_id=device.id,
                device_name=device.name,
                session_id=pouch.session_id,
                sequence_number=pouch.sequence_number,
                sequence_no=f"#{pouch.sequence_number:04d}",
                captured_at=as_utc(pouch.received_at),
                expected_count=pouch.expected_count,
                detected_count=pouch.detected_count,
                ai_result=AI_RESULTS.get(pouch.status),
                status=pouch.status,
                judgment=history[-1] if history else None,
                judgment_history=history[:-1],
                version=len(history),
            )
        )
    return inspections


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

    def append(event: FeedPouchEvent | FeedSessionEvent) -> None:
        pharmacy.inspection_seq = event.seq
        db.add(
            InspectionFeedEvent(
                pharmacy_id=pharmacy.id,
                seq=event.seq,
                payload=event.model_dump(mode="json", by_alias=True),
            )
        )

    for kind, pouch in changes:
        append(
            FeedPouchEvent(
                type=kind,
                seq=pharmacy.inspection_seq + 1,
                occurred_at=occurred_at,
                unconfirmed_count=current_count,
                inspection=inspections[pouch.id],
            )
        )
    for session in sessions:
        append(
            FeedSessionEvent(
                seq=pharmacy.inspection_seq + 1,
                occurred_at=occurred_at,
                unconfirmed_count=current_count,
                device_id=session.device_id,
                **session_summary(session).model_dump(),
            )
        )
