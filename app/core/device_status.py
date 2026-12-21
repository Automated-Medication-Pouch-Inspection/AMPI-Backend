from datetime import datetime, timedelta

from app.db.models import Device, as_utc
from app.schemas.devices import DeviceComponents, DeviceConnection, DeviceStatus
from app.schemas.inspection import MaskingStatus

HEARTBEAT_TIMEOUT = timedelta(seconds=30)


def heartbeat_deadline(device: Device) -> datetime | None:
    return as_utc(device.heartbeat_at) + HEARTBEAT_TIMEOUT if device.heartbeat_at else None


def device_masking_status(device: Device, now: datetime) -> MaskingStatus:
    deadline = heartbeat_deadline(device)
    if deadline is None or deadline <= now or device.heartbeat_expired_at is not None:
        return "unknown"
    return (device.telemetry or {}).get("masking_status", "unknown")


def device_status(device: Device, now: datetime) -> DeviceStatus:
    telemetry = device.telemetry or {}
    deadline = heartbeat_deadline(device)
    stale = deadline is not None and deadline <= now
    if device.heartbeat_expired_at is not None or stale:
        components = DeviceComponents(edge="disconnected")
    elif telemetry:
        components = DeviceComponents(edge="ok", **telemetry["components"])
    else:
        components = DeviceComponents()

    states = components.model_dump().values()
    connection: DeviceConnection
    if "disconnected" in states:
        connection = "offline"
    elif "waiting" in states:
        connection = "connecting"
    else:
        connection = "online"
    offline_since = as_utc(device.offline_since) if device.offline_since else None
    return DeviceStatus(
        components=components,
        connection=connection,
        masking_status=device_masking_status(device, now),
        offline_since=(offline_since or deadline) if connection == "offline" else None,
        heartbeat_at=as_utc(device.heartbeat_at) if device.heartbeat_at else None,
        software_version=telemetry.get("software_version"),
        model_version=telemetry.get("model_version"),
    )
