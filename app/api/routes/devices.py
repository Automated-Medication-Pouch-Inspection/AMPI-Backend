from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select

from app.api.responses import PHARMACY_ACCESS_ERRORS, ErrorDetail
from app.core.auth import (
    EDGE_TOKEN_PREFIX,
    EdgeCredentials,
    PharmacyAccess,
    digest_token,
    verify_edge_token,
)
from app.core.device_status import device_status, heartbeat_deadline
from app.core.inspection_feed import append_device_events, expire_heartbeats, lock_feed
from app.db.connection import Db
from app.db.models import Device, InspectionSession, Pouch, Role, as_utc, pouch_capture_time, utcnow
from app.schemas.devices import (
    CameraSelection,
    DeviceDetail,
    DeviceHeartbeat,
    DeviceRegistration,
    EdgeCredential,
    HeartbeatResult,
)

router = APIRouter(
    prefix="/pharmacies/{pharmacy_id}/devices", tags=["devices"], responses=PHARMACY_ACCESS_ERRORS
)


def require_manager(access: PharmacyAccess) -> None:
    if access.role != Role.MANAGER:
        raise HTTPException(status_code=403, detail="pharmacy_manager_required")


ManagerAccess = Annotated[None, Depends(require_manager)]


def find_device(db: Db, pharmacy_id: UUID, device_id: UUID) -> Device:
    device = db.scalar(
        select(Device)
        .where(Device.pharmacy_id == pharmacy_id, Device.id == device_id)
        .execution_options(populate_existing=True)
    )
    if device is None:
        raise HTTPException(status_code=404, detail="device_not_found")
    return device


def issue_token(device: Device, response: Response) -> EdgeCredential:
    token = EDGE_TOKEN_PREFIX + token_urlsafe(32)
    device.edge_token_hash = digest_token(token)
    response.headers["Cache-Control"] = "no-store"
    return EdgeCredential(device_id=device.id, edge_token=token)


def read_device_detail(db: Db, device: Device, response: Response) -> DeviceDetail:
    now = utcnow()
    status = device_status(device, now)
    deadline = heartbeat_deadline(device)
    fresh = deadline is not None and deadline > now and device.heartbeat_expired_at is None
    telemetry = (device.telemetry or {}) if fresh else {}
    last_capture = db.scalar(
        select(func.max(pouch_capture_time))
        .select_from(Pouch)
        .join(InspectionSession, Pouch.session_id == InspectionSession.id)
        .where(InspectionSession.device_id == device.id)
    )
    response.headers["Cache-Control"] = "no-store"
    return DeviceDetail(
        id=device.id,
        name=device.name,
        **status.model_dump(),
        last_capture_at=as_utc(last_capture) if last_capture is not None else None,
        cameras=telemetry.get("cameras", []),
        desired_camera_id=device.desired_camera_id,
        active_camera_id=telemetry.get("active_camera_id"),
        camera_selection_pending=(
            device.desired_camera_id is not None
            and device.desired_camera_id != telemetry.get("active_camera_id")
        ),
    )


@router.post(
    "",
    response_model=EdgeCredential,
    status_code=201,
    summary="장비 등록 및 Edge 토큰 발급",
    responses={
        409: {"model": ErrorDetail, "description": "같은 약국에 장비 이름이 이미 있습니다."}
    },
)
def register_device(
    pharmacy_id: UUID, body: DeviceRegistration, _: ManagerAccess, db: Db, response: Response
) -> EdgeCredential:
    pharmacy = lock_feed(db, pharmacy_id)
    existing = db.scalar(
        select(Device.id).where(Device.pharmacy_id == pharmacy_id, Device.name == body.name)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="device_name_already_used")
    device = Device(pharmacy_id=pharmacy_id, name=body.name)
    db.add(device)
    db.flush()
    credential = issue_token(device, response)
    now = utcnow()
    initial = device_status(device, now)
    append_device_events(db, pharmacy, device, initial, initial, now, details_changed=True)
    db.commit()
    return credential


@router.get("/{device_id}", response_model=DeviceDetail, summary="장비 상태 및 외부 카메라 조회")
def device_detail(
    device_id: UUID, access: PharmacyAccess, db: Db, response: Response
) -> DeviceDetail:
    return read_device_detail(db, find_device(db, access.pharmacy_id, device_id), response)


@router.post("/{device_id}/edge-token", response_model=EdgeCredential, summary="Edge 토큰 교체")
def rotate_token(
    pharmacy_id: UUID, device_id: UUID, _: ManagerAccess, db: Db, response: Response
) -> EdgeCredential:
    pharmacy = lock_feed(db, pharmacy_id)
    device = find_device(db, pharmacy_id, device_id)
    now = utcnow()
    previous = device_status(device, now)
    credential = issue_token(device, response)
    device.heartbeat_at = None
    device.heartbeat_expired_at = None
    device.offline_since = None
    device.telemetry = None
    append_device_events(
        db, pharmacy, device, previous, device_status(device, now), now, details_changed=True
    )
    db.commit()
    return credential


@router.put(
    "/{device_id}/camera",
    response_model=DeviceDetail,
    summary="영상 확인을 마친 카메라 적용 요청",
    description="Edge가 적용한 카메라 ID를 보고할 때까지 적용 대기로 표시합니다.",
    responses={
        409: {"model": ErrorDetail, "description": "현재 영상 확인이 가능한 카메라가 아닙니다."}
    },
)
def select_camera(
    device_id: UUID,
    body: CameraSelection,
    access: PharmacyAccess,
    db: Db,
    response: Response,
) -> DeviceDetail:
    pharmacy = lock_feed(db, access.pharmacy_id)
    device = find_device(db, access.pharmacy_id, device_id)
    detail = read_device_detail(db, device, response)
    if not any(camera.id == body.camera_id and camera.preview_ready for camera in detail.cameras):
        raise HTTPException(status_code=409, detail="camera_not_ready")
    if device.desired_camera_id != body.camera_id:
        device.desired_camera_id = body.camera_id
        now = utcnow()
        current = device_status(device, now)
        append_device_events(db, pharmacy, device, current, current, now, details_changed=True)
        db.commit()
        detail.desired_camera_id = body.camera_id
        detail.camera_selection_pending = body.camera_id != detail.active_camera_id
    return detail


@router.post(
    "/{device_id}/heartbeat",
    response_model=HeartbeatResult,
    summary="Edge 상태·카메라 목록 보고",
    description=(
        "장비 전용 Bearer 토큰으로 연결·마스킹 상태와 로컬 카메라 목록을 보냅니다. "
        "응답의 desiredCameraId는 프론트에서 요청한 설정입니다. "
        "카메라에 실제 적용한 뒤 다음 보고의 activeCameraId에 넣습니다."
    ),
    responses={
        409: {"model": ErrorDetail, "description": "같은 순번의 내용이 바뀌거나 오래된 보고입니다."}
    },
)
def report_heartbeat(
    pharmacy_id: UUID,
    device_id: UUID,
    body: DeviceHeartbeat,
    credentials: EdgeCredentials,
    db: Db,
    response: Response,
) -> HeartbeatResult:
    device = verify_edge_token(
        db.scalar(select(Device).where(Device.pharmacy_id == pharmacy_id, Device.id == device_id)),
        credentials,
    )
    pharmacy = lock_feed(db, pharmacy_id)
    db.refresh(device)
    verify_edge_token(device, credentials)
    previous_report = device.telemetry or {}
    report = body.model_dump(mode="json")
    report["cameras"].sort(key=lambda camera: camera["id"])
    previous_seq = previous_report.get("sequence", 0)
    if body.sequence <= previous_seq:
        if body.sequence != previous_seq or report != previous_report:
            raise HTTPException(status_code=409, detail="edge_report_conflict")
    else:
        now = utcnow()
        expire_heartbeats(db, pharmacy, now)
        previous = device_status(device, now)
        device.telemetry = report
        device.heartbeat_at = now
        device.heartbeat_expired_at = None
        if "disconnected" in report["components"].values():
            device.offline_since = device.offline_since or now
        else:
            device.offline_since = None
        details_changed = any(
            report[key] != previous_report.get(key)
            for key in ("cameras", "active_camera_id", "software_version", "model_version")
        )
        append_device_events(
            db,
            pharmacy,
            device,
            previous,
            device_status(device, now),
            now,
            details_changed=details_changed,
        )
        db.commit()
    response.headers["Cache-Control"] = "no-store"
    return HeartbeatResult(
        sequence=body.sequence,
        heartbeat_at=as_utc(device.heartbeat_at),
        desired_camera_id=device.desired_camera_id,
    )
