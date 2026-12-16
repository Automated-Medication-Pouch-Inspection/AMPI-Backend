from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.db.models import PouchErrorType, PouchStatus

type AiResult = Literal["match", "suspected", "unreadable"]


class FeedModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class FeedJudgment(FeedModel):
    decision: Literal["error", "false-positive", "unverifiable"]
    error_type: PouchErrorType | None = None
    memo: str
    action_done: bool
    action_done_at: datetime | None = Field(
        default=None, description="조치 완료로 저장된 판정 시각"
    )
    judged_by: str
    judged_at: datetime


class FeedImage(FeedModel):
    url: None = None
    masking_status: Literal["unknown"] = "unknown"


class FeedInspection(FeedModel):
    id: UUID = Field(description="상세 조회·판정 저장에 쓰는 포지 고유 ID")
    device_id: UUID
    device_name: str
    session_id: UUID
    sequence_number: int
    sequence_no: str = Field(description="화면에 표시하는 순번", examples=["#0008"])
    captured_at: datetime = Field(description="현재 포지 결과를 서버가 수신한 UTC 시각")
    expected_count: int | None = Field(description="확정 패턴의 기준 수량. 패턴 미확정 시 null.")
    detected_count: int | None = Field(description="검출 수량. 0은 0정, null은 판독 불가.")
    ai_result: AiResult | None
    status: PouchStatus = Field(
        description="anomaly, unreadable, pattern_unconfirmed 중 약사 판정이 없는 건은 미확인"
    )
    detections: list[dict] = Field(default_factory=list)
    image: FeedImage = Field(
        default_factory=FeedImage, description="현재 이미지 URL은 null이고 마스킹은 unknown입니다."
    )
    judgment: FeedJudgment | None
    judgment_history: list[FeedJudgment] = Field(description="이전 약사 판정 기록. 오래된 순.")
    version: int = Field(description="판정 버전. 미판정은 0.")


class FeedSession(FeedModel):
    session_no: str
    status: Literal["waiting-capture", "inspecting", "pattern-missing"]
    since: datetime
    pattern: list[int] | None


class FeedDevice(FeedModel):
    id: UUID
    name: str
    session: FeedSession | None = Field(
        description="현재 열린 검수 세션. 대기 중이면 null일 수 있음."
    )


class FeedEventBase(FeedModel):
    seq: int
    occurred_at: datetime
    unconfirmed_count: int


class FeedPouchEvent(FeedEventBase):
    type: Literal["inspection.created", "inspection.updated", "inspection.judged"]
    inspection: FeedInspection


class FeedSessionEvent(FeedEventBase, FeedSession):
    type: Literal["session.status"] = "session.status"
    device_id: UUID


FeedEvent = Annotated[FeedPouchEvent | FeedSessionEvent, Field(discriminator="type")]


class FeedSnapshot(FeedModel):
    last_seq: int = Field(description="스냅샷에 반영된 마지막 이벤트 순번")
    devices: list[FeedDevice]
    inspections: list[FeedInspection]
    unconfirmed_count: int = Field(description="최근 포지 조회 한도와 무관한 약국 전체 미확인 수")


class FeedPage(FeedModel):
    events: list[FeedEvent]
    next_seq: int
    has_more: bool
