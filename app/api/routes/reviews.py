from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.inspection import PageOffset, PageSize
from app.core.auth import CurrentSession, PharmacyAccess
from app.core.inspection_feed import REVIEWABLE, append_feed, lock_feed, pharmacy_pouches
from app.db.connection import Db
from app.db.models import Pharmacy, Pouch, PouchReview, PouchStatus, utcnow
from app.schemas.inspection import PouchResponse, ReviewRequest, ReviewResponse

router = APIRouter(prefix="/pharmacies/{pharmacy_id}/pouches", tags=["reviews"])


def find_pouch(db: Session, pharmacy_id: UUID, pouch_id: UUID, *, lock: bool = False) -> Pouch:
    query = pharmacy_pouches(pharmacy_id).where(Pouch.id == pouch_id)
    pouch = db.scalar(query.with_for_update(of=Pouch) if lock else query)
    if pouch is None:
        raise HTTPException(status_code=404, detail="pouch_not_found")
    return pouch


def record_review(db: Session, pharmacy: Pharmacy, pouch: Pouch, review: PouchReview) -> None:
    pouch.reviewed_at = review.created_at
    pouch.review_decision = review.decision
    db.add(review)
    append_feed(db, pharmacy, changes=[("inspection.judged", pouch)])


@router.get("", response_model=list[PouchResponse])
def list_pouches(
    access: PharmacyAccess,
    db: Db,
    status: PouchStatus | None = None,
    unreviewed_only: bool = False,
    limit: PageSize = 50,
    offset: PageOffset = 0,
) -> list[Pouch]:
    query = pharmacy_pouches(access.pharmacy_id)
    if status is not None:
        query = query.where(Pouch.status == status)
    if unreviewed_only:
        query = query.where(Pouch.status.in_(REVIEWABLE), Pouch.reviewed_at.is_(None))
    return list(
        db.scalars(
            query.order_by(Pouch.received_at.desc(), Pouch.id.desc()).limit(limit).offset(offset)
        )
    )


@router.get("/{pouch_id}/reviews", response_model=list[ReviewResponse])
def list_reviews(pouch_id: UUID, access: PharmacyAccess, db: Db) -> list[PouchReview]:
    find_pouch(db, access.pharmacy_id, pouch_id)
    return list(
        db.scalars(
            select(PouchReview)
            .where(PouchReview.pouch_id == pouch_id)
            .order_by(PouchReview.created_at, PouchReview.id)
        )
    )


@router.post("/{pouch_id}/reviews", response_model=ReviewResponse, status_code=201)
def review_pouch(
    pouch_id: UUID,
    body: ReviewRequest,
    access: PharmacyAccess,
    authentication: CurrentSession,
    db: Db,
) -> PouchReview:
    pharmacy = lock_feed(db, access.pharmacy_id)
    pouch = find_pouch(db, access.pharmacy_id, pouch_id, lock=True)
    if pouch.status not in REVIEWABLE:
        raise HTTPException(status_code=409, detail="pouch_not_reviewable")

    review = PouchReview(
        pouch_id=pouch.id,
        reviewer_id=authentication.account.id,
        decision=body.decision,
        action_completed=body.action_completed,
        note=body.note,
        created_at=utcnow(),
    )
    record_review(db, pharmacy, pouch, review)
    db.commit()
    return review
