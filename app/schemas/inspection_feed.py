from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.db.models import PouchErrorType, PouchStatus
from app.schemas.devices import DeviceComponents, DeviceStatus
from app.schemas.inspection import CameraView, Detection, MaskingStatus, UnreadableReason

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
    url: str | None = Field(default=None, description="마스킹된 이미지의 인증 필요 상대 URL")
    masking_status: MaskingStatus = "unknown"


class FeedCameraImage(FeedImage):
    view: CameraView
    detected_count: int | None
    detections: list[Detection]


class FeedInspection(FeedModel):
    id: UUID = Field(description="상세 조회·판정 저장에 쓰는 포지 고유 ID")
    device_id: UUID
    device_name: str
    session_id: UUID
    sequence_number: int
    sequence_no: str = Field(description="화면에 표시하는 순번", examples=["#0008"])
    captured_at: datetime = Field(description="실제 촬영 UTC 시각. 미전송 시 서버 수신 시각.")
    expected_count: int | None = Field(description="확정 패턴의 기준 수량. 패턴 미확정 시 null.")
    detected_count: int | None = Field(description="검출 수량. 0은 0정, null은 판독 불가.")
    ai_result: AiResult | None
    status: PouchStatus = Field(
        description="anomaly, unreadable, pattern_unconfirmed 중 약사 판정이 없는 건은 미확인"
    )
    unreadable_reason: UnreadableReason | None = Field(
        default=None, description="상·하단 검출 수량이 불일치하면 camera_count_mismatch"
    )
    detections: list[Detection] = Field(default_factory=list, description="대표 이미지의 검출 위치")
    image: FeedImage = Field(
        default_factory=FeedImage,
        description="마스킹된 상단 우선 대표 이미지. 상단이 없거나 표시할 수 없으면 하단 사용.",
    )
    images: list[FeedCameraImage] = Field(
        default_factory=list, description="상·하단 촬영본과 카메라별 검출 수량 및 위치"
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
    status: DeviceStatus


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


class FeedDeviceEvent(FeedEventBase):
    type: Literal["device.status"] = "device.status"
    device_id: UUID
    components: DeviceComponents
    device_status: DeviceStatus


class FeedMaskingEvent(FeedEventBase):
    type: Literal["masking.status"] = "masking.status"
    device_id: UUID
    status: MaskingStatus


FeedEvent = Annotated[
    FeedPouchEvent | FeedSessionEvent | FeedDeviceEvent | FeedMaskingEvent,
    Field(discriminator="type"),
]


class InspectionCounts(FeedModel):
    today_count: int = Field(ge=0, description="오늘 한국 날짜에 촬영한 약포지 수")
    today_suspected_count: int = Field(ge=0, description="오늘 AI 이상 가능성으로 분류한 약포지 수")
    unconfirmed_count: int = Field(ge=0, description="날짜와 관계없이 약사 판정이 필요한 포지 수")
    unconfirmed_unreadable_count: int = Field(ge=0, description="미확인 중 판독 불가 포지 수")


class DeviceInspectionCounts(InspectionCounts):
    device_id: UUID


class FeedSummary(FeedModel):
    day: date = Field(description="오늘 집계 기준일. Asia/Seoul 기준.")
    pharmacy: InspectionCounts
    devices: list[DeviceInspectionCounts]


class FeedUnconfirmedPage(FeedModel):
    items: list[FeedInspection]
    next_after_id: UUID | None = Field(description="다음 호출의 afterId. 마지막 페이지는 null.")


class FeedSnapshot(FeedModel):
    last_seq: int = Field(description="스냅샷에 반영된 마지막 이벤트 순번")
    devices: list[FeedDevice]
    inspections: list[FeedInspection]
    unconfirmed_count: int = Field(description="최근 포지 조회 한도와 무관한 약국 전체 미확인 수")
    summary: FeedSummary
    unconfirmed: FeedUnconfirmedPage


class FeedPage(FeedModel):
    events: list[FeedEvent]
    next_seq: int
    has_more: bool
