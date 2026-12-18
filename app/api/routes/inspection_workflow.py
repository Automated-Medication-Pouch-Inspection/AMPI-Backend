from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, tuple_

from app.api.responses import PHARMACY_ACCESS_ERRORS
from app.api.routes.reviews import find_pouch, record_review
from app.core.auth import CurrentSession, PharmacyAccess
from app.core.device_status import device_masking_status
from app.core.inspection_feed import (
    AI_RESULTS,
    KOREA,
    REVIEWABLE,
    UNCONFIRMED,
    count_unconfirmed,
    korean_midnight,
    lock_feed,
    pharmacy_pouches,
    read_inspections,
)
from app.db.connection import Db
from app.db.models import (
    Device,
    InspectionSession,
    Pouch,
    PouchErrorType,
    PouchImage,
    PouchReview,
    ReviewDecision,
    as_utc,
    pouch_capture_time,
    utcnow,
)
from app.schemas.inspection import CameraView
from app.schemas.inspection_feed import AiResult
from app.schemas.inspection_workflow import (
    HistoryPage,
    HistoryPeriod,
    HistoryRange,
    InspectionDetail,
    JudgmentConflict,
    JudgmentDecision,
    JudgmentInput,
    JudgmentKeyConflict,
    JudgmentResult,
)

router = APIRouter(
    prefix="/pharmacies/{pharmacy_id}/inspections",
    tags=["inspection workflow"],
    responses=PHARMACY_ACCESS_ERRORS,
)
HISTORY_DAYS = {"today": 1, "yesterday": 1, "7d": 7, "30d": 30}
JUDGMENT_DECISIONS = {
    "error": ReviewDecision.CONFIRMED_ERROR,
    "false-positive": ReviewDecision.FALSE_ALARM,
}
STATUS_BY_AI_RESULT = {result: status for status, result in AI_RESULTS.items()}
JUDGMENT_REQUEST_EXAMPLES = {
    "confirmed_error": {
        "summary": "실제 오류 · 정제 부족",
        "value": {
            "decision": "error",
            "errorType": "missing",
            "memo": "수량 재확인",
            "actionDone": True,
            "version": 0,
            "idempotencyKey": "70000000-0000-4000-8000-000000000004",
        },
    },
    "false_positive": {
        "summary": "AI 오검출",
        "value": {
            "decision": "false-positive",
            "memo": "실물 개수 확인",
            "version": 0,
            "idempotencyKey": "70000000-0000-4000-8000-000000000005",
        },
    },
}


@router.get(
    "",
    response_model=HistoryPage,
    summary="검수 이력과 필터 조회",
    description=(
        "한국 시간 기준 날짜 범위에서 최신순으로 조회합니다. 값이 없는 선택 필터는 생략합니다. "
        "최대 페이지를 넘기면 마지막 페이지를, 결과가 비어 있으면 1페이지를 반환합니다."
    ),
)
def inspection_history(
    access: PharmacyAccess,
    db: Db,
    response: Response,
    period: Annotated[
        HistoryPeriod, Query(description="오늘·어제·오늘 포함 최근 7일 또는 30일")
    ] = ("today"),
    device_id: Annotated[UUID | None, Query(alias="deviceId", description="등록 장비 UUID")] = None,
    ai_result: Annotated[AiResult | None, Query(alias="aiResult")] = None,
    decision: JudgmentDecision | None = None,
    error_type: Annotated[
        PouchErrorType | None, Query(alias="errorType", description="최신 약사 판정의 오류 유형")
    ] = None,
    unconfirmed_only: Annotated[
        bool, Query(alias="unconfirmedOnly", description="약사 판정이 필요한 미확인 포지만 조회")
    ] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 20,
) -> HistoryPage:
    today = utcnow().astimezone(KOREA).date()
    end = today - timedelta(days=1) if period == "yesterday" else today
    start = end - timedelta(days=HISTORY_DAYS[period] - 1)
    query = pharmacy_pouches(access.pharmacy_id).where(
        pouch_capture_time >= korean_midnight(start),
        pouch_capture_time < korean_midnight(end + timedelta(days=1)),
    )
    if device_id is not None:
        query = query.where(Device.id == device_id)
    if ai_result is not None:
        query = query.where(Pouch.status == STATUS_BY_AI_RESULT[ai_result])
    if decision is not None:
        query = query.where(Pouch.review_decision == JUDGMENT_DECISIONS[decision])
    if error_type is not None:
        latest_review_id = (
            select(PouchReview.id)
            .where(PouchReview.pouch_id == Pouch.id)
            .order_by(PouchReview.created_at.desc(), PouchReview.id.desc())
            .limit(1)
            .correlate(Pouch)
            .scalar_subquery()
        )
        query = query.join(PouchReview, PouchReview.id == latest_review_id).where(
            PouchReview.error_type == error_type
        )
    if unconfirmed_only:
        query = query.where(UNCONFIRMED)

    total = db.scalar(query.with_only_columns(func.count())) or 0
    page = min(page, max(1, (total + page_size - 1) // page_size))
    pouch_ids = list(
        db.scalars(
            query.with_only_columns(Pouch.id)
            .order_by(pouch_capture_time.desc(), Pouch.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    )
    items = {
        item.id: item for item in read_inspections(db, access.pharmacy_id, pouch_ids=pouch_ids)
    }
    response.headers["Cache-Control"] = "no-store"
    return HistoryPage(
        items=[items[pouch_id] for pouch_id in pouch_ids],
        total=total,
        page=page,
        page_size=page_size,
        range=HistoryRange(from_date=start, to=end),
    )


@router.get(
    "/{pouch_id}",
    response_model=InspectionDetail,
    summary="약포지 상세와 직전·직후 ID",
    description=(
        "포지 UUID로 개별 포지, 약사 판정과 재판정 이력을 조회합니다. "
        "`prevId`와 `nextId`는 같은 장비의 같은 한국 촬영 날짜에 속한 인접 포지입니다. "
        "`images`에서 상·하단 촬영본과 검출 위치, 마스킹 상태를 확인할 수 있습니다."
    ),
)
def inspection_detail(
    pouch_id: UUID, access: PharmacyAccess, db: Db, response: Response
) -> InspectionDetail:
    pouch = find_pouch(db, access.pharmacy_id, pouch_id)
    current = read_inspections(db, access.pharmacy_id, pouch_ids=[pouch_id])[0]
    day = current.captured_at.astimezone(KOREA).date()
    neighbors = (
        pharmacy_pouches(access.pharmacy_id)
        .with_only_columns(Pouch.id)
        .where(
            Device.id == current.device_id,
            pouch_capture_time >= korean_midnight(day),
            pouch_capture_time < korean_midnight(day + timedelta(days=1)),
        )
    )
    order = tuple_(pouch_capture_time, Pouch.id)
    position = (as_utc(pouch.captured_at or pouch.received_at), pouch.id)
    prev_id = db.scalar(
        neighbors.where(order < position)
        .order_by(pouch_capture_time.desc(), Pouch.id.desc())
        .limit(1)
    )
    next_id = db.scalar(
        neighbors.where(order > position).order_by(pouch_capture_time, Pouch.id).limit(1)
    )
    response.headers["Cache-Control"] = "no-store"
    return InspectionDetail(**current.model_dump(), prev_id=prev_id, next_id=next_id)


@router.get(
    "/{pouch_id}/images/{view}",
    response_class=Response,
    summary="마스킹된 상·하단 약포지 이미지 조회",
    description=(
        "상세 또는 실시간 응답에 포함된 상대 URL입니다. "
        "로그인한 해당 약국 구성원만 마스킹이 완료된 촬영본을 읽을 수 있습니다."
    ),
    responses={200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}}},
)
def inspection_image(pouch_id: UUID, view: CameraView, access: PharmacyAccess, db: Db) -> Response:
    row = db.execute(
        select(PouchImage.content, Device)
        .join(Pouch, Pouch.id == PouchImage.pouch_id)
        .join(InspectionSession, InspectionSession.id == Pouch.session_id)
        .join(Device, Device.id == InspectionSession.device_id)
        .where(
            Device.pharmacy_id == access.pharmacy_id,
            PouchImage.pouch_id == pouch_id,
            PouchImage.view == view,
            PouchImage.masking_status == "ok",
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="inspection_image_not_found")
    content, device = row
    if device.edge_token_hash is not None and device_masking_status(device, utcnow()) != "ok":
        raise HTTPException(status_code=404, detail="inspection_image_not_found")
    return Response(
        content=content,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/{pouch_id}/judgment",
    response_model=JudgmentResult,
    summary="약사 판정 저장 및 재판정",
    description=(
        "상세에서 읽은 `version`으로 판정을 저장합니다. 실제 오류에는 `errorType`이 필수이며, "
        "AI 오검출에는 `errorType`과 `actionDone`을 생략합니다. 같은 요청을 재시도할 때는 "
        "같은 `idempotencyKey`를 사용합니다. 버전 충돌 시 응답의 최상위 `current`를 표시하고, "
        "사용자가 다시 저장하면 최신 버전과 새 키를 사용합니다. "
        "개수가 일치한 포지나 패턴 학습 중인 포지를 판정하면 "
        "`422 pouch_not_reviewable`을 반환합니다."
    ),
    responses={
        409: {
            "model": JudgmentConflict | JudgmentKeyConflict,
            "description": (
                "버전이 오래된 경우 최상위 current, 같은 키를 다른 요청에 쓴 경우 "
                "detail: judgment_idempotency_key_reused를 반환합니다."
            ),
        }
    },
)
def save_judgment(
    pouch_id: UUID,
    body: Annotated[JudgmentInput, Body(openapi_examples=JUDGMENT_REQUEST_EXAMPLES)],
    access: PharmacyAccess,
    authentication: CurrentSession,
    db: Db,
    response: Response,
) -> JudgmentResult | JSONResponse:
    pharmacy = lock_feed(db, access.pharmacy_id)
    pouch = find_pouch(db, access.pharmacy_id, pouch_id, lock=True)
    current = read_inspections(db, pharmacy.id, pouch_ids=[pouch_id])[0]
    decision = JUDGMENT_DECISIONS[body.decision]
    action_done = bool(body.action_done)
    memo = body.memo.strip()
    existing = db.scalar(
        select(PouchReview).where(
            PouchReview.pouch_id == pouch_id,
            PouchReview.reviewer_id == authentication.account.id,
            PouchReview.idempotency_key == body.idempotency_key,
        )
    )
    if existing is not None:
        if (
            existing.request_version != body.version
            or existing.decision != decision
            or existing.error_type != body.error_type
            or existing.action_completed != action_done
            or existing.note != memo
        ):
            return JSONResponse(
                status_code=409,
                content=JudgmentKeyConflict().model_dump(),
                headers={"Cache-Control": "no-store"},
            )
    elif current.version != body.version:
        return JSONResponse(
            status_code=409,
            content=JudgmentConflict(current=current).model_dump(mode="json", by_alias=True),
            headers={"Cache-Control": "no-store"},
        )
    else:
        if pouch.status not in REVIEWABLE:
            raise HTTPException(status_code=422, detail="pouch_not_reviewable")
        review = PouchReview(
            pouch_id=pouch_id,
            reviewer_id=authentication.account.id,
            decision=decision,
            error_type=body.error_type,
            action_completed=action_done,
            note=memo,
            idempotency_key=body.idempotency_key,
            request_version=body.version,
            created_at=utcnow(),
        )
        record_review(db, pharmacy, pouch, review)
        current = read_inspections(db, pharmacy.id, pouch_ids=[pouch_id])[0]

    result = JudgmentResult(
        inspection=current, unconfirmed_count=count_unconfirmed(db, pharmacy.id)
    )
    if existing is None:
        db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result
