from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.db.models import PouchErrorType
from app.schemas.inspection_feed import FeedInspection, FeedModel

type JudgmentDecision = Literal["error", "false-positive"]
type HistoryPeriod = Literal["today", "yesterday", "7d", "30d"]


class InspectionDetail(FeedInspection):
    prev_id: UUID | None = Field(description="같은 장비·한국 날짜의 직전 포지 ID. 없으면 null.")
    next_id: UUID | None = Field(description="같은 장비·한국 날짜의 직후 포지 ID. 없으면 null.")


class JudgmentInput(FeedModel):
    decision: JudgmentDecision
    error_type: PouchErrorType | None = None
    memo: str = Field(default="", max_length=1000, pattern=r"^[^\x00]*$")
    action_done: bool | None = None
    version: int = Field(ge=0, strict=True, description="요청 전에 확인한 포지 버전. 미판정은 0.")
    idempotency_key: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[!-~]+$",
        description="동일 저장 요청을 재시도할 때 재사용하는 키.",
    )

    @model_validator(mode="after")
    def validate_error_details(self) -> Self:
        if self.decision == "error" and self.error_type is None:
            raise ValueError("errorType is required for an error judgment")
        if self.decision == "false-positive" and (
            self.error_type is not None or self.action_done is not None
        ):
            raise ValueError("errorType and actionDone are only available for error judgments")
        return self


class JudgmentResult(FeedModel):
    inspection: FeedInspection
    unconfirmed_count: int


class JudgmentConflict(FeedModel):
    current: FeedInspection


class JudgmentKeyConflict(FeedModel):
    detail: Literal["judgment_idempotency_key_reused"] = "judgment_idempotency_key_reused"


class HistoryRange(FeedModel):
    from_date: date = Field(alias="from")
    to: date


class HistoryPage(FeedModel):
    items: list[FeedInspection]
    total: int
    page: int
    page_size: int
    range: HistoryRange
