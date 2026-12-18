from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, computed_field, model_validator

from app.db.models import PouchStatus, ReviewDecision

MAX_DB_INTEGER = 2_147_483_647
MAX_CAMERA_IMAGE_BYTES = 512 * 1024

type CameraView = Literal["top", "bottom"]
type MaskingStatus = Literal["ok", "failed", "unknown"]
type UnreadableReason = Literal["camera_count_mismatch"]


class Detection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: float = Field(ge=0, le=1, strict=True)
    y: float = Field(ge=0, le=1, strict=True)
    width: float = Field(gt=0, le=1, strict=True)
    height: float = Field(gt=0, le=1, strict=True)

    @model_validator(mode="after")
    def fits_image(self) -> Self:
        if self.x + self.width > 1 + 1e-9 or self.y + self.height > 1 + 1e-9:
            raise ValueError("검출 위치는 이미지 범위 안에 있어야 합니다.")
        return self


class CameraCapture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    view: CameraView
    masking_status: MaskingStatus
    detected_count: Annotated[int, Field(strict=True, ge=0, le=MAX_DB_INTEGER)] | None = None
    detections: list[Detection] = Field(
        default_factory=list, max_length=128, description="해당 이미지의 좌상단 기준 비율 좌표"
    )
    image_base64: str | None = Field(
        default=None,
        min_length=1,
        max_length=4 * ((MAX_CAMERA_IMAGE_BYTES + 2) // 3),
        description="마스킹 완료 후의 JPEG 또는 PNG 바이트를 인코딩한 순수 Base64. 최대 512 KiB.",
    )

    @model_validator(mode="after")
    def check_masking(self) -> Self:
        if (self.masking_status == "ok") != (self.image_base64 is not None):
            raise ValueError("마스킹 완료된 촬영본에만 이미지 데이터를 보내야 합니다.")
        if self.masking_status != "ok" and self.detections:
            raise ValueError("이미지가 표시되지 않는 촬영본은 검출 위치를 보내지 않습니다.")
        return self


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
                {
                    "sequence_number": 4,
                    "detected_count": 1,
                    "captures": [
                        {
                            "view": "top",
                            "masking_status": "ok",
                            "detected_count": 1,
                            "detections": [{"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.8}],
                            "image_base64": (
                                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4"
                                "//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
                            ),
                        }
                    ],
                },
                {
                    "sequence_number": 5,
                    "detected_count": 3,
                    "captured_at": "2026-12-17T14:30:00Z",
                    "captures": [
                        {"view": "top", "masking_status": "unknown", "detected_count": 3},
                        {"view": "bottom", "masking_status": "failed", "detected_count": 2},
                    ],
                },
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
    captured_at: AwareDatetime | None = Field(default=None, description="시간대가 포함된 촬영 시각")
    captures: list[CameraCapture] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def unique_views(self) -> Self:
        if len({capture.view for capture in self.captures}) != len(self.captures):
            raise ValueError("상단 및 하단 촬영본은 각각 한 번만 보낼 수 있습니다.")
        return self


class PouchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    sequence_number: int
    detected_count: int | None
    expected_count: int | None
    status: PouchStatus
    received_at: datetime
    captured_at: datetime | None
    unreadable_reason: UnreadableReason | None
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
