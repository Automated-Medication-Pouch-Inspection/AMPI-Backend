from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.alias_generators import to_camel

from app.schemas.inspection import MaskingStatus

type ComponentStatus = Literal["ok", "warning", "disconnected", "waiting"]
type DeviceConnection = Literal["online", "offline", "connecting"]
type CameraId = Annotated[
    str, StringConstraints(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\x7f]+$")
]
type Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]


class DeviceModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class DeviceRegistration(DeviceModel):
    name: Label


class EdgeCredential(DeviceModel):
    device_id: UUID
    edge_token: str = Field(description="한 번만 표시하는 장비 전용 Bearer 토큰")


class CameraCandidate(DeviceModel):
    id: CameraId
    name: Label
    preview_ready: bool = Field(description="Edge가 해당 카메라에서 영상을 읽는 데 성공했는지 여부")


class CameraSelection(DeviceModel):
    camera_id: CameraId


class ReportedComponents(DeviceModel):
    camera: ComponentStatus
    server: ComponentStatus


class DeviceComponents(ReportedComponents):
    camera: ComponentStatus = "waiting"
    server: ComponentStatus = "waiting"
    edge: ComponentStatus = "waiting"


class DeviceHeartbeat(DeviceModel):
    sequence: int = Field(
        strict=True,
        ge=1,
        le=9_007_199_254_740_991,
        description="장비 토큰별로 증가하는 번호. 재시도는 같은 번호와 본문을 사용합니다.",
    )
    components: ReportedComponents
    masking_status: MaskingStatus
    software_version: Label | None = None
    model_version: Label | None = None
    cameras: list[CameraCandidate] = Field(max_length=32)
    active_camera_id: CameraId | None = Field(
        default=None, description="이 보고 시점에 Edge가 실제 적용한 카메라 ID"
    )

    @model_validator(mode="after")
    def validate_cameras(self) -> Self:
        camera_ids = {camera.id for camera in self.cameras}
        if len(camera_ids) != len(self.cameras):
            raise ValueError("카메라 ID는 중복될 수 없습니다.")
        if self.active_camera_id is not None and self.active_camera_id not in camera_ids:
            raise ValueError("현재 적용된 카메라가 연결 목록에 없습니다.")
        return self


class DeviceStatus(DeviceModel):
    components: DeviceComponents
    connection: DeviceConnection
    masking_status: MaskingStatus
    offline_since: datetime | None = None
    heartbeat_at: datetime | None = None
    software_version: Label | None = None
    model_version: Label | None = None


class DeviceDetail(DeviceStatus):
    id: UUID
    name: Label
    last_capture_at: datetime | None = None
    cameras: list[CameraCandidate]
    desired_camera_id: CameraId | None
    active_camera_id: CameraId | None
    camera_selection_pending: bool


class HeartbeatResult(DeviceModel):
    sequence: int
    heartbeat_at: datetime
    desired_camera_id: CameraId | None
