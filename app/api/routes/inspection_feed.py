from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import select

from app.api.responses import PHARMACY_ACCESS_ERRORS, ErrorDetail
from app.core.auth import PharmacyAccess
from app.core.device_status import device_status
from app.core.inspection_feed import (
    due_heartbeats,
    expire_heartbeats,
    lock_feed,
    read_inspections,
    read_summary,
    read_unconfirmed,
    session_summary,
)
from app.db.connection import Db
from app.db.models import Device, InspectionFeedEvent, InspectionSession, Pharmacy, utcnow
from app.schemas.inspection_feed import (
    FeedDevice,
    FeedPage,
    FeedSnapshot,
    FeedSummary,
    FeedUnconfirmedPage,
)

router = APIRouter(
    prefix="/pharmacies/{pharmacy_id}/inspection-feed",
    tags=["live inspection"],
    responses=PHARMACY_ACCESS_ERRORS,
)
PageSize = Annotated[
    int, Query(ge=1, le=100, description="한 번에 반환할 최대 포지 또는 이벤트 수")
]
DEFAULT_UNCONFIRMED_LIMIT = 20
AfterSeq = Annotated[
    int,
    Query(
        alias="afterSeq",
        ge=0,
        le=9_007_199_254_740_991,
        description="첫 요청은 스냅샷의 lastSeq, 이후에는 마지막으로 반영한 nextSeq",
    ),
]


@router.get(
    "/snapshot",
    response_model=FeedSnapshot,
    summary="실시간 검수 화면 초기 상태",
    description=(
        "장비와 열린 검수 세션, 최신 약포지 목록, 오늘 집계와 미확인 목록 첫 페이지, "
        "스냅샷에 반영된 마지막 순번을 반환합니다. 약국을 바꾸거나 커서를 잃으면 다시 호출합니다."
    ),
)
def snapshot(
    access: PharmacyAccess, db: Db, response: Response, limit: PageSize = 50
) -> FeedSnapshot:
    pharmacy = lock_feed(db, access.pharmacy_id)
    now = utcnow()
    expired = expire_heartbeats(db, pharmacy, now)
    rows = db.execute(
        select(Device, InspectionSession)
        .outerjoin(
            InspectionSession,
            (InspectionSession.device_id == Device.id) & InspectionSession.ended_at.is_(None),
        )
        .where(Device.pharmacy_id == pharmacy.id)
        .order_by(Device.name, Device.id)
    )
    devices = [
        FeedDevice(
            id=device.id,
            name=device.name,
            session=session_summary(session) if session is not None else None,
            status=device_status(device, now),
        )
        for device, session in rows
    ]
    response.headers["Cache-Control"] = "no-store"
    summary = read_summary(db, pharmacy.id, now)
    result = FeedSnapshot(
        last_seq=pharmacy.inspection_seq,
        devices=devices,
        inspections=read_inspections(db, pharmacy.id, limit=limit),
        unconfirmed_count=summary.pharmacy.unconfirmed_count,
        summary=summary,
        unconfirmed=read_unconfirmed(db, pharmacy.id, limit=DEFAULT_UNCONFIRMED_LIMIT),
    )
    if expired:
        db.commit()
    return result


@router.get(
    "/summary",
    response_model=FeedSummary,
    summary="오늘 검수·AI 이상 가능성 및 미확인 건수 조회",
    description=(
        "한국 시간의 오늘 검수 건수와 AI 이상 가능성 건수를 약국 전체 및 장비별로 집계합니다. "
        "미확인 건수와 그중 판독 불가 건수는 날짜 제한 없이 집계합니다."
    ),
)
def summary(access: PharmacyAccess, db: Db, response: Response) -> FeedSummary:
    response.headers["Cache-Control"] = "no-store"
    return read_summary(db, access.pharmacy_id, utcnow())


@router.get(
    "/unconfirmed",
    response_model=FeedUnconfirmedPage,
    summary="전체 미확인 약포지 최신순 조회",
    description=(
        "날짜와 최근 촬영 목록 상한에 관계없이 약사 판정이 필요한 포지를 조회합니다. "
        "필요하면 장비를 선택하고, 다음 페이지는 응답의 `nextAfterId`로 조회합니다."
    ),
    responses={
        404: {
            "model": ErrorDetail,
            "description": "약국 또는 선택한 장비에서 커서의 포지를 찾을 수 없습니다.",
        }
    },
)
def unconfirmed(
    access: PharmacyAccess,
    db: Db,
    response: Response,
    limit: PageSize = DEFAULT_UNCONFIRMED_LIMIT,
    device_id: Annotated[UUID | None, Query(alias="deviceId")] = None,
    after_id: Annotated[UUID | None, Query(alias="afterId")] = None,
) -> FeedUnconfirmedPage:
    lock_feed(db, access.pharmacy_id)
    response.headers["Cache-Control"] = "no-store"
    return read_unconfirmed(
        db, access.pharmacy_id, limit=limit, device_id=device_id, after_id=after_id
    )


@router.get(
    "/events",
    response_model=FeedPage,
    summary="마지막으로 반영한 순번 이후의 검수 변경 조회",
    description=(
        "이벤트를 순번 오름차순으로 적용하고 커서를 `nextSeq`로 옮깁니다. "
        "`hasMore`가 참이면 바로 다음 페이지를 조회합니다. "
        "`inspection.updated`는 패턴 재계산으로 발생할 수 있어 약사 판정 `version`이 "
        "같아도 이벤트의 `seq` 기준으로 반영합니다."
    ),
    responses={
        409: {
            "model": ErrorDetail,
            "description": "커서가 현재 약국의 순번을 넘었습니다. 스냅샷부터 다시 조회하세요.",
            "content": {
                "application/json": {"example": {"detail": "inspection_feed_cursor_ahead"}}
            },
        },
    },
)
def events(
    access: PharmacyAccess,
    db: Db,
    response: Response,
    after_seq: AfterSeq = 0,
    limit: PageSize = 50,
) -> FeedPage:
    pharmacy_id = access.pharmacy_id
    now = utcnow()
    if (
        db.scalar(due_heartbeats(pharmacy_id, now).with_only_columns(Device.id).limit(1))
        is not None
    ):
        pharmacy = lock_feed(db, pharmacy_id)
        expire_heartbeats(db, pharmacy, now)
        db.commit()
    head = db.scalar(select(Pharmacy.inspection_seq).where(Pharmacy.id == pharmacy_id))
    if head is None:
        raise HTTPException(status_code=404, detail="pharmacy_not_found")
    if after_seq > head:
        raise HTTPException(status_code=409, detail="inspection_feed_cursor_ahead")
    rows = list(
        db.scalars(
            select(InspectionFeedEvent)
            .where(
                InspectionFeedEvent.pharmacy_id == pharmacy_id,
                InspectionFeedEvent.seq > after_seq,
                InspectionFeedEvent.seq <= head,
            )
            .order_by(InspectionFeedEvent.seq)
            .limit(limit)
        )
    )
    next_seq = rows[-1].seq if rows else after_seq
    response.headers["Cache-Control"] = "no-store"
    return FeedPage(
        events=[row.payload for row in rows],
        next_seq=next_seq,
        has_more=next_seq < head,
    )
