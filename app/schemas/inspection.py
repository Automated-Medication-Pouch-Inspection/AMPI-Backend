from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from app.db.models import PouchStatus, ReviewDecision

MAX_DB_INTEGER = 2_147_483_647


class DeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str


class StartInspectionRequest(BaseModel):
    session_id: UUID


class InspectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_id: UUID
    started_by: UUID
    started_at: datetime
    ended_at: datetime | None
    pattern: list[int] | None

    @computed_field
    @property
    def pattern_status(self) -> Literal["learning", "confirmed", "unconfirmed"]:
        if self.pattern is not None:
            return "confirmed"
        return "learning" if self.ended_at is None else "unconfirmed"


class ReceivePouchRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"sequence_number": 1, "detected_count": 3},
                {"sequence_number": 2, "detected_count": 0},
                {"sequence_number": 3, "detected_count": None},
            ]
        }
    )

    sequence_number: int = Field(strict=True, ge=1, le=MAX_DB_INTEGER)
    detected_count: int | None = Field(
        strict=True,
        ge=0,
        le=MAX_DB_INTEGER,
        description="검출한 알약 개수입니다. 0은 0정이고 null은 판독 불가입니다.",
    )


class PouchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    sequence_number: int
    detected_count: int | None
    expected_count: int | None
    status: PouchStatus
    received_at: datetime
    reviewed_at: datetime | None
    review_decision: ReviewDecision | None


class ReviewRequest(BaseModel):
    decision: ReviewDecision
    action_completed: bool = False
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_completed_action(self) -> "ReviewRequest":
        if self.action_completed and self.decision != ReviewDecision.CONFIRMED_ERROR:
            raise ValueError("action_completed requires a confirmed error")
        return self


class ReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    pouch_id: UUID
    reviewer_id: UUID
    decision: ReviewDecision
    action_completed: bool
    note: str | None
    created_at: datetime
