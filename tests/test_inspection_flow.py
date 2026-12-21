from base64 import b64encode
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from os import environ
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import devices, inspection_feed, inspection_workflow
from app.api.routes import inspection as inspection_routes
from app.core.auth import SESSION_COOKIE, digest_token, password_hasher
from app.core.config import Settings
from app.core.patterns import learn_pattern
from app.db.connection import postgres_url
from app.db.models import (
    Account,
    Base,
    Device,
    InspectionSession,
    LoginSession,
    Membership,
    Pharmacy,
    Pouch,
    PouchStatus,
    Role,
    utcnow,
)
from app.main import create_app
from app.video_inspection import InspectionReplay, VideoPouch, submit_counts

PASSWORD = "pharmacy-test-only-passphrase"


@pytest.mark.parametrize(
    ("observations", "expected"),
    [
        ([(1, 2), (2, 2), (3, 2), (4, 2), (5, 2)], [2]),
        (list(enumerate([1, 3, 2, 1, 3, 2], start=1)), [1, 3, 2]),
        (list(enumerate([3, 3, 1, 3, 3, 1], start=1)), [3, 3, 1]),
        (list(enumerate([2, 3, 2, 3, 2], start=2)), [3, 2]),
        ([(1, 3), (2, 2), (4, 2), (5, 3), (6, 2)], None),
    ],
)
def test_learning_preserves_physical_pouch_order(observations, expected):
    assert learn_pattern(observations) == expected


@pytest.fixture
def test_engine() -> Iterator[Engine]:
    url = environ.get("MEDILUX_TEST_DATABASE_URL")
    if url is None:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        try:
            yield engine
        finally:
            engine.dispose()
        return

    database_url = postgres_url(SecretStr(url))
    admin = create_engine(database_url)
    schema = f"ampi_test_{uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(database_url, connect_args={"options": f"-c search_path={schema}"})
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.fixture
def pharmacy_api(test_engine):
    Base.metadata.create_all(test_engine)
    factory = sessionmaker(test_engine, expire_on_commit=False)
    with factory() as db:
        account = Account(
            email="manager@example.com",
            display_name="Test Manager",
            password_hash=password_hasher.hash(PASSWORD),
        )
        pharmacy = Pharmacy(name="Accessible Pharmacy")
        other_pharmacy = Pharmacy(name="Inaccessible Pharmacy")
        db.add_all([account, pharmacy, other_pharmacy])
        db.flush()
        device = Device(pharmacy_id=pharmacy.id, name="Device 1")
        other_device = Device(pharmacy_id=other_pharmacy.id, name="Device 2")
        db.add_all(
            [
                device,
                other_device,
                Membership(account_id=account.id, pharmacy_id=pharmacy.id, role=Role.MANAGER),
            ]
        )
        db.commit()

    app = create_app(Settings(_env_file=None, database_url=None))
    app.state.db_session_factory = factory
    with TestClient(app) as client:
        yield client, pharmacy, device, other_pharmacy, other_device


def login(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "Manager@example.com",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_device_provision_camera_confirmation_and_silent_disconnect(
    pharmacy_api, test_engine, monkeypatch
):
    client, pharmacy, _, _, other_device = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    registered = client.post(f"{base}/devices", headers=headers, json={"name": "New Edge"})
    assert registered.status_code == 201
    assert registered.headers["cache-control"] == "no-store"
    device_id = registered.json()["deviceId"]
    token = registered.json()["edgeToken"]
    edge = {"Authorization": f"Bearer {token}"}
    detail_url = f"{base}/devices/{device_id}"
    heartbeat = f"{detail_url}/heartbeat"
    assert (
        client.post(f"{base}/devices", headers=headers, json={"name": "New Edge"}).status_code
        == 409
    )
    assert client.get(detail_url, headers=headers).json()["connection"] == "connecting"
    with sessionmaker(test_engine)() as db:
        assert db.get(Device, UUID(device_id)).edge_token_hash == digest_token(token)
        account_id = db.scalar(select(Account.id).where(Account.email == "manager@example.com"))
        membership = db.get(Membership, (account_id, pharmacy.id))
        membership.role = Role.PHARMACIST
        db.commit()
    assert (
        client.post(f"{base}/devices", headers=headers, json={"name": "Blocked"}).status_code == 403
    )
    assert client.post(f"{detail_url}/edge-token", headers=headers).status_code == 403

    now = utcnow()
    monkeypatch.setattr(devices, "utcnow", lambda: now)
    monkeypatch.setattr(inspection_feed, "utcnow", lambda: now)
    report = {
        "sequence": 1,
        "components": {"camera": "ok", "server": "ok"},
        "maskingStatus": "ok",
        "softwareVersion": "1.0.0",
        "modelVersion": "pill-counter-v7",
        "cameras": [
            {"id": "camera-01", "name": "Upper", "previewReady": True},
            {"id": "camera-02", "name": "Lower", "previewReady": False},
        ],
        "activeCameraId": None,
    }
    other_heartbeat = (
        f"/api/v1/pharmacies/{other_device.pharmacy_id}/devices/{other_device.id}/heartbeat"
    )
    assert client.post(other_heartbeat, headers=edge, json=report).status_code == 401
    assert client.post(heartbeat, headers=headers, json=report).status_code == 401
    assert client.post(heartbeat, headers=edge, json=report).status_code == 200
    selection = f"{detail_url}/camera"
    assert client.put(selection, headers=headers, json={"cameraId": "camera-02"}).status_code == 409
    waiting = client.put(selection, headers=headers, json={"cameraId": "camera-01"}).json()
    assert waiting["cameraSelectionPending"] and waiting["activeCameraId"] is None
    acknowledged = {**report, "sequence": 2, "activeCameraId": "camera-01"}
    assert (
        client.post(heartbeat, headers=edge, json=acknowledged).json()["desiredCameraId"]
        == "camera-01"
    )
    connected = client.get(detail_url, headers=headers).json()
    assert connected["connection"] == "online"
    assert connected["modelVersion"] == "pill-counter-v7"
    assert not connected["cameraSelectionPending"]

    feed = f"{base}/inspection-feed"
    cursor = client.get(f"{feed}/snapshot", headers=headers).json()["lastSeq"]
    now += timedelta(seconds=31)
    repeat = client.post(heartbeat, headers=edge, json=acknowledged)
    assert repeat.json()["heartbeatAt"] == connected["heartbeatAt"]
    conflicting = {**acknowledged, "softwareVersion": "2.0.0"}
    assert client.post(heartbeat, headers=edge, json=conflicting).status_code == 409
    expired = client.get(f"{feed}/events", headers=headers, params={"afterSeq": cursor}).json()
    assert [event["type"] for event in expired["events"]] == ["device.status", "masking.status"]
    assert expired["events"][0]["components"]["edge"] == "disconnected"
    offline = client.get(detail_url, headers=headers).json()
    assert offline["offlineSince"] is not None and offline["cameras"] == []
    cursor = expired["nextSeq"]
    assert (
        client.get(f"{feed}/events", headers=headers, params={"afterSeq": cursor}).json()["events"]
        == []
    )
    assert (
        client.post(heartbeat, headers=edge, json={**acknowledged, "sequence": 3}).status_code
        == 200
    )
    recovered = client.get(f"{feed}/events", headers=headers, params={"afterSeq": cursor}).json()
    assert recovered["events"][0]["deviceStatus"]["connection"] == "online"
    assert recovered["events"][0]["deviceStatus"]["offlineSince"] is None
    assert recovered["events"][1]["status"] == "ok"


def test_edge_token_can_only_submit_own_pouch_and_masking_protects_image(pharmacy_api):
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    detail = f"{base}/devices/{device.id}"
    key = client.post(f"{detail}/edge-token", headers=headers).json()["edgeToken"]
    edge = {"Authorization": f"Bearer {key}"}
    alternate = client.post(f"{base}/devices", headers=headers, json={"name": "Alternate"}).json()
    alternate_edge = {"Authorization": f"Bearer {alternate['edgeToken']}"}
    session_id = str(uuid4())
    started = client.post(
        f"{detail}/inspection-sessions", headers=headers, json={"session_id": session_id}
    )
    assert started.status_code == 201
    payload = {
        "sequence_number": 1,
        "detected_count": 3,
        "captures": [
            {
                "view": "top",
                "masking_status": "ok",
                "image_base64": (
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4"
                    "//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
                ),
            }
        ],
    }
    receive = f"{base}/inspection-sessions/{session_id}/pouches"
    assert client.post(receive, headers=alternate_edge, json=payload).status_code == 401
    assert client.get(detail, headers=edge).status_code == 401
    assert client.post(receive, headers=edge, json=payload).json() == {
        "detail": "edge_device_unavailable"
    }
    report = {
        "sequence": 1,
        "components": {"camera": "ok", "server": "ok"},
        "maskingStatus": "ok",
        "cameras": [],
    }
    assert client.post(f"{detail}/heartbeat", headers=edge, json=report).status_code == 200
    saved = client.post(receive, headers=edge, json=payload)
    assert saved.status_code == 201
    pouch_url = f"{base}/inspections/{saved.json()['id']}"
    image_url = client.get(pouch_url, headers=headers).json()["image"]["url"]
    assert client.get(image_url, headers=headers).status_code == 200
    assert client.get(detail, headers=headers).json()["lastCaptureAt"] is not None
    failed = {**report, "sequence": 2, "maskingStatus": "failed"}
    assert client.post(f"{detail}/heartbeat", headers=edge, json=failed).status_code == 200
    assert client.get(image_url, headers=headers).status_code == 404
    assert client.get(pouch_url, headers=headers).json()["image"] == {
        "url": None,
        "maskingStatus": "failed",
    }
    next_pouch = {**payload, "sequence_number": 2}
    assert client.post(receive, headers=edge, json=next_pouch).json() == {
        "detail": "edge_masking_unavailable"
    }
    no_image = {**next_pouch, "captures": []}
    assert client.post(receive, headers=edge, json=no_image).status_code == 201
    assert client.post(f"{detail}/edge-token", headers=headers).status_code == 200
    assert client.post(f"{detail}/heartbeat", headers=edge, json=report).status_code == 401
    assert client.post(receive, headers=edge, json=payload).status_code == 401


def test_camera_evidence_round_trips_through_detail_feed_and_protected_images(
    pharmacy_api, test_engine
):
    client, pharmacy, device, other_pharmacy, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session_id = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": session_id},
        ).status_code
        == 201
    )

    source = BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "fixture metadata")
    with Image.new("RGBA", (8, 8), (255, 0, 0, 0)) as pixels:
        pixels.putpixel((1, 1), (255, 255, 255, 255))
        pixels.save(source, format="PNG", pnginfo=info)
    encoded = b64encode(source.getvalue()).decode("ascii")
    detection = {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5}
    captured_at = (utcnow() - timedelta(days=1)).replace(microsecond=0)
    captures = [
        {
            "view": view,
            "masking_status": "ok",
            "detected_count": count,
            "image_base64": encoded,
            "detections": [detection],
        }
        for view, count in [("top", 3), ("bottom", 2)]
    ]
    payload = {
        "sequence_number": 1,
        "detected_count": 3,
        "captured_at": captured_at.isoformat(),
        "captures": captures,
    }
    receive = f"{base}/inspection-sessions/{session_id}/pouches"
    response = client.post(receive, headers=headers, json=payload)
    assert response.status_code == 201, response.json()
    row = response.json()
    assert row["detected_count"] is None
    assert row["status"] == "unreadable"
    assert row["unreadable_reason"] == "camera_count_mismatch"
    detail_url = f"{base}/inspections/{row['id']}"
    detail = client.get(detail_url, headers=headers).json()
    assert detail["capturedAt"] == captured_at.isoformat().replace("+00:00", "Z")
    assert detail["unreadableReason"] == "camera_count_mismatch"
    assert [(image["view"], image["detectedCount"]) for image in detail["images"]] == [
        ("top", 3),
        ("bottom", 2),
    ]
    assert detail["detections"] == [detection]
    assert detail["image"] == {"url": f"{detail_url}/images/top", "maskingStatus": "ok"}
    assert client.get(f"{base}/inspections?period=yesterday", headers=headers).json()["total"] == 1

    snapshot = f"{base}/inspection-feed/snapshot"
    cursor = client.get(snapshot, headers=headers).json()["lastSeq"]
    events = client.get(f"{base}/inspection-feed/events", headers=headers).json()["events"]
    assert events[-1]["inspection"]["images"] == detail["images"]
    assert "image_base64" not in events[-1]["inspection"]["images"][0]
    repeated = client.post(receive, headers=headers, json={**payload, "captures": captures[::-1]})
    assert repeated.status_code == 200
    assert repeated.json()["id"] == row["id"]
    different = {**payload, "captures": [{**captures[0], "detections": []}, captures[1]]}
    assert client.post(receive, headers=headers, json=different).json() == {
        "detail": "pouch_capture_conflict"
    }
    assert client.get(snapshot, headers=headers).json()["lastSeq"] == cursor

    image_url = detail["image"]["url"]
    assert client.get(image_url).status_code == 401
    other_base = f"/api/v1/pharmacies/{other_pharmacy.id}"
    with sessionmaker(test_engine)() as db:
        account_id = db.scalar(select(Account.id).where(Account.email == "manager@example.com"))
        db.add(Membership(account_id=account_id, pharmacy_id=other_pharmacy.id, role=Role.MANAGER))
        db.commit()
    assert client.get(f"{other_base}/devices", headers=headers).status_code == 200
    assert client.get(image_url.replace(base, other_base), headers=headers).status_code == 404
    image = client.get(image_url, headers=headers)
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert "no-store" in image.headers["cache-control"]
    with Image.open(BytesIO(image.content)) as shown:
        assert shown.getpixel((0, 0)) == (0, 0, 0)
        assert shown.getpixel((1, 1)) == (255, 255, 255)
        assert "Comment" not in shown.info


def test_camera_capture_with_failed_masking_rejects_pixels_and_never_serves_an_image(pharmacy_api):
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session_id = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": session_id},
        ).status_code
        == 201
    )
    receive = f"{base}/inspection-sessions/{session_id}/pouches"
    blocked = {"view": "top", "masking_status": "failed", "detected_count": 3}
    payload = {"sequence_number": 1, "detected_count": 3}
    rejected = client.post(
        receive,
        headers=headers,
        json={**payload, "captures": [{**blocked, "image_base64": "ZnJhbWUtaW1hZ2U="}]},
    )
    assert rejected.status_code == 422
    assert "ZnJhbWUtaW1hZ2U=" not in rejected.text
    malformed = client.post(
        receive,
        headers=headers,
        json={
            **payload,
            "captures": [{**blocked, "masking_status": "ok", "image_base64": "ZnJhbWUtaW1hZ2U="}],
        },
    )
    assert malformed.status_code == 422
    assert malformed.json() == {"detail": "invalid_capture_image"}
    assert client.get(receive, headers=headers).json() == []

    saved = client.post(receive, headers=headers, json={**payload, "captures": [blocked]})
    assert saved.status_code == 201
    detail_url = f"{base}/inspections/{saved.json()['id']}"
    detail = client.get(detail_url, headers=headers).json()
    assert detail["image"] == {"url": None, "maskingStatus": "failed"}
    assert detail["images"][0]["detections"] == []
    assert client.get(f"{detail_url}/images/top", headers=headers).status_code == 404


def test_video_report_submission_preserves_unreadable_and_zero_pouch_order(pharmacy_api):
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    session_id = uuid4()
    start = client.post(
        f"/api/v1/pharmacies/{pharmacy.id}/devices/{device.id}/inspection-sessions",
        headers=headers,
        json={"session_id": str(session_id)},
    )
    assert start.status_code == 201
    report = InspectionReplay(
        pharmacy_id=pharmacy.id,
        session_id=session_id,
        pouches=[
            VideoPouch(sequence_number=1, detected_count=3, frame_seconds=1.0, status="counted"),
            VideoPouch(
                sequence_number=2,
                detected_count=None,
                frame_seconds=2.0,
                status="frame_disagreement",
            ),
            VideoPouch(sequence_number=3, detected_count=0, frame_seconds=3.0, status="counted"),
        ],
        review_ranges=[],
    )
    responses = []

    def post(path, payload):
        responses.append(client.post(path, headers=headers, json=payload).status_code)

    submit_counts(report, post)
    submit_counts(report, post)

    assert responses == [201, 201, 201, 200, 200, 200]
    path = f"/api/v1/pharmacies/{pharmacy.id}/inspection-sessions/{session_id}/pouches"
    rows = client.get(path, headers=headers).json()
    assert [(row["sequence_number"], row["detected_count"]) for row in rows] == [
        (1, 3),
        (2, None),
        (3, 0),
    ]
    assert rows[1]["status"] == "unreadable"


def test_login_logout_and_pharmacy_isolation(pharmacy_api):
    client, pharmacy, _, other_pharmacy, other_device = pharmacy_api
    assert client.get("/api/v1/pharmacies").status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login",
            json={
                "email": "manager@example.com",
                "password": "invalid-password",
            },
        ).status_code
        == 401
    )
    headers = login(client)
    res = client.get("/api/v1/pharmacies", headers=headers)
    assert res.json() == [{"id": str(pharmacy.id), "name": pharmacy.name, "role": "manager"}]
    assert (
        client.get(f"/api/v1/pharmacies/{other_pharmacy.id}/devices", headers=headers).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/pharmacies/{pharmacy.id}/devices/{other_device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": str(uuid4())},
        ).status_code
        == 404
    )
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_browser_login_restores_the_only_pharmacy_and_revokes_cookie_at_logout(pharmacy_api):
    client, pharmacy, _, other_pharmacy, _ = pharmacy_api
    origin = {"Origin": "http://localhost:5173"}
    assert client.get("/api/v1/auth/session").status_code == 401

    response = client.post(
        "/api/v1/auth/session",
        headers=origin,
        json={"email": "manager@example.com", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-credentials"] == "true"
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/api/v1" in cookie
    session = response.json()
    expected_pharmacy = {"id": str(pharmacy.id), "name": pharmacy.name}
    assert set(session) == {"user", "pharmacies", "pharmacy"}
    assert session["pharmacies"] == [expected_pharmacy]
    assert session["pharmacy"] == expected_pharmacy
    assert session["user"]["role"] == "manager"
    assert client.get("/api/v1/auth/session").json() == session
    assert client.get(f"/api/v1/pharmacies/{pharmacy.id}/devices").status_code == 200
    assert client.get(f"/api/v1/pharmacies/{other_pharmacy.id}/devices").status_code == 404
    assert (
        client.get("/api/v1/auth/session", headers={"Authorization": "Basic invalid"}).status_code
        == 401
    )

    token = response.cookies[SESSION_COOKIE]
    logout = client.post("/api/v1/auth/logout", headers=origin)
    assert logout.status_code == 204
    assert "Max-Age=0" in logout.headers["set-cookie"]
    assert client.get("/api/v1/auth/session").status_code == 401
    assert (
        client.get(
            "/api/v1/auth/session", headers={"Cookie": f"{SESSION_COOKIE}={token}"}
        ).status_code
        == 401
    )


def test_browser_requires_selection_and_uses_the_role_for_the_selected_pharmacy(
    pharmacy_api, test_engine
):
    client, pharmacy, _, second_pharmacy, _ = pharmacy_api
    with sessionmaker(test_engine)() as db:
        account_id = db.scalar(select(Account.id).where(Account.email == "manager@example.com"))
        db.add(
            Membership(account_id=account_id, pharmacy_id=second_pharmacy.id, role=Role.PHARMACIST)
        )
        db.commit()

    origin = {"Origin": "http://testserver"}
    response = client.post(
        "/api/v1/auth/session",
        headers=origin,
        json={"email": "manager@example.com", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert len(response.json()["pharmacies"]) == 2
    assert response.json()["pharmacy"] is None
    assert client.get(f"/api/v1/pharmacies/{pharmacy.id}/devices").status_code == 403
    selection_path = "/api/v1/auth/session/pharmacy"
    assert (
        client.put(selection_path, json={"pharmacyId": str(pharmacy.id)}, headers=origin).json()[
            "user"
        ]["role"]
        == "manager"
    )
    assert (
        client.put(selection_path, json={"pharmacyId": str(uuid4())}, headers=origin).status_code
        == 403
    )
    selected = client.put(
        selection_path, json={"pharmacyId": str(second_pharmacy.id)}, headers=origin
    )
    assert selected.status_code == 200
    assert selected.json()["user"]["role"] == "pharmacist"
    assert client.get("/api/v1/auth/session").json()["pharmacy"]["id"] == str(second_pharmacy.id)
    assert client.get(f"/api/v1/pharmacies/{pharmacy.id}/devices").status_code == 403
    assert client.get(f"/api/v1/pharmacies/{second_pharmacy.id}/devices").status_code == 200


def test_browser_session_rejects_untrusted_writes_and_sets_secure_cookie_on_https(pharmacy_api):
    client, _, _, _, _ = pharmacy_api
    credentials = {"email": "manager@example.com", "password": PASSWORD}
    login_url = "https://testserver/api/v1/auth/session"
    assert client.post(login_url, json=credentials).status_code == 403
    assert (
        client.post(
            login_url, json=credentials, headers={"Origin": "https://unexpected.example"}
        ).status_code
        == 403
    )
    session = client.post(login_url, json=credentials, headers={"Origin": "https://testserver"})
    assert session.status_code == 200
    assert "Secure" in session.headers["set-cookie"]
    logout_path = "https://testserver/api/v1/auth/logout"
    assert client.post(logout_path).status_code == 403
    assert (
        client.post(logout_path, headers={"Origin": "https://unexpected.example"}).status_code
        == 403
    )
    assert client.get(login_url).status_code == 200


def test_relogin_rotates_cookie_and_expired_session_cannot_be_restored(pharmacy_api, test_engine):
    client, _, _, _, _ = pharmacy_api
    credentials = {"email": "manager@example.com", "password": PASSWORD}
    login_url = "/api/v1/auth/session"
    origin = {"Origin": "http://testserver"}
    first = client.post(login_url, json=credentials, headers=origin).cookies[SESSION_COOKIE]
    second = client.post(login_url, json=credentials, headers=origin).cookies[SESSION_COOKIE]
    assert first != second
    with sessionmaker(test_engine)() as db:
        assert db.get(LoginSession, digest_token(first)) is None
        session = db.get(LoginSession, digest_token(second))
        assert session is not None
        session.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert client.get(login_url).status_code == 401


def test_inspection_backfills_anomalies_and_keeps_review_history(pharmacy_api):
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session_id = str(uuid4())
    start = f"{base}/devices/{device.id}/inspection-sessions"
    session = f"{base}/inspection-sessions/{session_id}"
    pouches = f"{session}/pouches"
    request = {"session_id": session_id}
    assert client.post(start, json=request, headers=headers).status_code == 201
    assert client.post(start, json=request, headers=headers).status_code == 200

    for position, count in enumerate((3, 1, 3, 2, 3, 2, 3, 2), start=1):
        observed = {"sequence_number": position, "detected_count": count}
        assert client.post(pouches, headers=headers, json=observed).status_code == 201
    assert client.post(pouches, headers=headers, json=observed).status_code == 200
    assert (
        client.post(pouches, headers=headers, json={**observed, "detected_count": 4}).status_code
        == 409
    )
    assert client.get(session, headers=headers).json()["pattern"] == [3, 2]

    pending = f"{base}/pouches?unreviewed_only=true"
    candidates = client.get(pending, headers=headers).json()
    assert len(candidates) == 1
    candidate = candidates[0]
    assert (candidate["sequence_number"], candidate["expected_count"]) == (2, 2)
    assert candidate["detected_count"] == 1
    reviews = f"{base}/pouches/{candidate['id']}/reviews"
    assert (
        client.post(
            reviews,
            headers=headers,
            json={
                "decision": "confirmed_error",
                "action_completed": True,
                "note": "Counted again.",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            reviews,
            headers=headers,
            json={"decision": "false_alarm", "note": "Updated after reviewing the pouch."},
        ).status_code
        == 201
    )
    assert client.get(pending, headers=headers).json() == []
    assert [item["decision"] for item in client.get(reviews, headers=headers).json()] == [
        "confirmed_error",
        "false_alarm",
    ]

    replacement = {"session_id": str(uuid4())}
    assert client.post(start, json=replacement, headers=headers).status_code == 201
    assert client.get(session, headers=headers).json()["ended_at"] is not None
    assert len(client.get(pouches, headers=headers).json()) == 8
    assert len(client.get(reviews, headers=headers).json()) == 2


def test_short_session_remains_unconfirmed_and_zero_is_readable(pharmacy_api):
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session_id = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": session_id},
        ).status_code
        == 201
    )
    session = f"{base}/inspection-sessions/{session_id}"
    pouches = f"{session}/pouches"
    for position, count in [(1, 0), (3, None)]:
        assert (
            client.post(
                pouches,
                headers=headers,
                json={
                    "sequence_number": position,
                    "detected_count": count,
                },
            ).status_code
            == 201
        )
    feed = f"{base}/inspection-feed"
    before_close = client.get(f"{feed}/snapshot", headers=headers).json()
    closed = client.post(f"{session}/close", headers=headers).json()
    assert closed["pattern_status"] == "unconfirmed"
    recorded = client.get(pouches, headers=headers).json()
    assert [(item["detected_count"], item["status"]) for item in recorded] == [
        (0, "pattern_unconfirmed"),
        (None, "unreadable"),
    ]
    closing_events = client.get(
        f"{feed}/events", headers=headers, params={"afterSeq": before_close["lastSeq"]}
    ).json()["events"]
    assert [event["type"] for event in closing_events] == ["inspection.updated", "session.status"]
    assert closing_events[0]["inspection"]["status"] == "pattern_unconfirmed"
    assert closing_events[1]["status"] == "waiting-capture"
    assert closing_events[1]["unconfirmedCount"] == 2
    assert (
        client.post(
            pouches,
            headers=headers,
            json={
                "sequence_number": 2,
                "detected_count": 1,
            },
        ).status_code
        == 409
    )


def test_inspection_feed_resumes_pattern_updates_and_reviews_without_duplicates(pharmacy_api):
    client, pharmacy, device, other_pharmacy, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    feed = f"{base}/inspection-feed"
    session_id = str(uuid4())
    start = f"{base}/devices/{device.id}/inspection-sessions"
    pouches = f"{base}/inspection-sessions/{session_id}/pouches"
    assert client.get(f"{feed}/snapshot").status_code == 401
    assert (
        client.get(
            f"/api/v1/pharmacies/{other_pharmacy.id}/inspection-feed/events", headers=headers
        ).status_code
        == 404
    )
    empty = client.get(f"{feed}/snapshot", headers=headers)
    assert empty.headers["cache-control"] == "no-store"
    initial = empty.json()
    assert initial.pop("unconfirmed") == {"items": [], "nextAfterId": None}
    counts = initial.pop("summary")
    assert set(counts["pharmacy"].values()) == {0}
    assert counts["devices"] == [{"deviceId": str(device.id), **counts["pharmacy"]}]
    assert initial == {
        "lastSeq": 0,
        "devices": [
            {
                "id": str(device.id),
                "name": device.name,
                "session": None,
                "status": {
                    "components": {"camera": "waiting", "edge": "waiting", "server": "waiting"},
                    "connection": "connecting",
                    "maskingStatus": "unknown",
                    "offlineSince": None,
                    "heartbeatAt": None,
                    "softwareVersion": None,
                    "modelVersion": None,
                },
            }
        ],
        "inspections": [],
        "unconfirmedCount": 0,
    }
    assert client.post(start, headers=headers, json={"session_id": session_id}).status_code == 201

    def capture(number, count, *, status_code=201):
        result = client.post(
            pouches,
            headers=headers,
            json={"sequence_number": number, "detected_count": count},
        )
        assert result.status_code == status_code
        return result.json()

    for number in range(1, 5):
        capture(number, 3)
    before = client.get(f"{feed}/snapshot", headers=headers).json()
    assert before["lastSeq"] == 5
    assert before["devices"][0]["session"]["status"] == "pattern-missing"
    first = before["inspections"][-1]
    assert first["sequenceNo"] == "#0001"
    assert (first["status"], first["aiResult"], first["expectedCount"]) == ("learning", None, None)
    assert first["capturedAt"].endswith("Z")

    capture(5, 3)
    anomaly = capture(6, 2)
    capture(7, None)
    capture(7, None, status_code=200)
    review_url = f"{base}/pouches/{anomaly['id']}/reviews"
    for decision in ("confirmed_error", "false_alarm"):
        assert (
            client.post(review_url, headers=headers, json={"decision": decision}).status_code == 201
        )

    pending_events = []
    cursor = before["lastSeq"]
    for _ in range(5):
        page = client.get(
            f"{feed}/events", headers=headers, params={"afterSeq": cursor, "limit": 2}
        ).json()
        pending_events.extend(page["events"])
        cursor = page["nextSeq"]
        if not page["hasMore"]:
            break
    assert [event["seq"] for event in pending_events] == list(range(6, 16))
    updates = [
        event["inspection"] for event in pending_events if event["type"] == "inspection.updated"
    ]
    assert [item["sequenceNumber"] for item in updates] == [1, 2, 3, 4]
    assert all((item["aiResult"], item["expectedCount"]) == ("match", 3) for item in updates)
    unreadable = next(
        event["inspection"]
        for event in pending_events
        if event["type"] == "inspection.created" and event["inspection"]["sequenceNumber"] == 7
    )
    assert (unreadable["detectedCount"], unreadable["aiResult"]) == (None, "unreadable")
    assert unreadable["image"] == {"url": None, "maskingStatus": "unknown"}
    judged = [
        event["inspection"] for event in pending_events if event["type"] == "inspection.judged"
    ]
    assert [item["version"] for item in judged] == [1, 2]
    assert judged[-1]["judgment"]["decision"] == "false-positive"
    assert judged[-1]["judgment"]["judgedBy"] == "Test Manager"
    assert judged[-1]["judgmentHistory"][0]["decision"] == "error"
    after = client.get(f"{feed}/snapshot", headers=headers).json()
    assert after["lastSeq"] == cursor
    assert after["unconfirmedCount"] == pending_events[-1]["unconfirmedCount"] == 1
    assert after["devices"][0]["session"]["pattern"] == [3]
    assert client.get(f"{feed}/events", headers=headers, params={"afterSeq": cursor}).json() == {
        "events": [],
        "nextSeq": cursor,
        "hasMore": False,
    }
    assert (
        client.get(f"{feed}/events", headers=headers, params={"afterSeq": cursor + 1}).status_code
        == 409
    )


def test_browser_judgment_retries_conflicts_and_preserves_history(pharmacy_api):
    client, pharmacy, device, other_pharmacy, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session_id = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            json={"session_id": session_id},
            headers=headers,
        ).status_code
        == 201
    )
    ids = []
    for number, count in enumerate((3, 3, 3, 3, 3, 2, None), start=1):
        capture = client.post(
            f"{base}/inspection-sessions/{session_id}/pouches",
            headers=headers,
            json={"sequence_number": number, "detected_count": count},
        )
        assert capture.status_code == 201
        ids.append(capture.json()["id"])
    detail_path = f"{base}/inspections/{ids[5]}"
    judgment_path = f"{detail_path}/judgment"
    assert client.get(detail_path).status_code == 401
    assert (
        client.get(
            f"/api/v1/pharmacies/{other_pharmacy.id}/inspections/{ids[5]}", headers=headers
        ).status_code
        == 404
    )
    detail = client.get(detail_path, headers=headers).json()
    assert (detail["prevId"], detail["nextId"], detail["version"]) == (ids[4], ids[6], 0)
    request = {
        "decision": "error",
        "errorType": "missing",
        "actionDone": True,
        "memo": "  수량 재확인  ",
        "version": 0,
        "idempotencyKey": "first",
    }
    assert (
        client.post(judgment_path, headers=headers, json={**request, "errorType": None}).status_code
        == 422
    )
    assert (
        client.post(
            judgment_path, headers=headers, json={**request, "decision": "false-positive"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"{base}/inspections/{ids[4]}/judgment", headers=headers, json=request
        ).status_code
        == 422
    )

    snapshot_path = f"{base}/inspection-feed/snapshot"
    before = client.get(snapshot_path, headers=headers).json()
    saved = client.post(judgment_path, headers=headers, json=request)
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert result["unconfirmedCount"] == 1
    inspection = result["inspection"]
    original = inspection["judgment"]
    assert inspection["version"] == 1 and inspection["judgmentHistory"] == []
    assert original["errorType"] == "missing" and original["memo"] == "수량 재확인"
    assert original["judgedBy"] == "Test Manager"
    assert original["actionDoneAt"] == original["judgedAt"]
    assert client.post(judgment_path, headers=headers, json=request).json() == result
    assert client.get(snapshot_path, headers=headers).json()["lastSeq"] == before["lastSeq"] + 1

    changed = {"decision": "false-positive", "version": 0, "idempotencyKey": "second"}
    stale = client.post(judgment_path, headers=headers, json=changed)
    assert stale.status_code == 409 and stale.json() == {"current": inspection}
    reused = client.post(judgment_path, headers=headers, json={**request, "memo": "different"})
    assert (
        reused.status_code == 409 and reused.json()["detail"] == "judgment_idempotency_key_reused"
    )
    revised = client.post(judgment_path, headers=headers, json={**changed, "version": 1}).json()
    assert revised["inspection"]["version"] == 2
    assert revised["inspection"]["judgmentHistory"] == [original]
    assert revised["inspection"]["judgment"]["errorType"] is None
    assert revised["inspection"]["judgment"]["actionDoneAt"] is None
    assert client.post(judgment_path, headers=headers, json=request).json() == revised
    events = client.get(
        f"{base}/inspection-feed/events", headers=headers, params={"afterSeq": before["lastSeq"]}
    ).json()["events"]
    assert [event["inspection"]["version"] for event in events] == [1, 2]
    assert all(event["type"] == "inspection.judged" for event in events)


def test_browser_inspection_history_filters_by_korean_day_and_latest_judgment(
    pharmacy_api, test_engine, monkeypatch
):
    client, pharmacy, device, _, other_device = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    path = f"{base}/inspections"
    session_id = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": session_id},
        ).status_code
        == 201
    )
    ids = []
    for number, count in enumerate((None, None, None), start=1):
        capture = client.post(
            f"{base}/inspection-sessions/{session_id}/pouches",
            headers=headers,
            json={"sequence_number": number, "detected_count": count},
        )
        assert capture.status_code == 201
        ids.append(capture.json()["id"])
    midnight = datetime(2026, 12, 13, 15, tzinfo=UTC)
    monkeypatch.setattr(inspection_workflow, "utcnow", lambda: midnight + timedelta(hours=1))
    with sessionmaker(test_engine)() as db:
        for pouch_id, offset in zip(ids, (-1, 0, 1), strict=True):
            db.get(Pouch, UUID(pouch_id)).received_at = midnight + timedelta(seconds=offset)
        db.commit()

    today = client.get(path, headers=headers).json()
    assert today["range"] == {"from": "2026-12-14", "to": "2026-12-14"}
    assert [item["id"] for item in today["items"]] == [ids[2], ids[1]]
    detail = client.get(f"{path}/{ids[1]}", headers=headers).json()
    assert (detail["prevId"], detail["nextId"]) == (None, ids[2])
    yesterday = client.get(path, headers=headers, params={"period": "yesterday"}).json()
    assert yesterday["range"] == {"from": "2026-12-13", "to": "2026-12-13"}
    assert [item["id"] for item in yesterday["items"]] == [ids[0]]
    week = client.get(
        path, headers=headers, params={"period": "7d", "page": 9, "pageSize": 1}
    ).json()
    assert week["range"]["from"] == "2026-12-08"
    assert (week["page"], week["pageSize"], week["total"], week["items"][0]["id"]) == (
        3,
        1,
        3,
        ids[0],
    )
    assert (
        client.get(path, headers=headers, params={"deviceId": str(other_device.id)}).json()["total"]
        == 0
    )

    review_path = f"{path}/{ids[1]}/judgment"
    request = {"decision": "error", "errorType": "extra", "version": 0, "idempotencyKey": "a"}
    assert client.post(review_path, headers=headers, json=request).status_code == 200
    filtered = client.get(
        path,
        headers=headers,
        params={
            "errorType": "extra",
            "decision": "error",
            "deviceId": str(device.id),
            "aiResult": "unreadable",
        },
    ).json()
    assert [item["id"] for item in filtered["items"]] == [ids[1]]
    pending = client.get(path, headers=headers, params={"unconfirmedOnly": "true"}).json()
    assert [item["id"] for item in pending["items"]] == [ids[2]]

    monkeypatch.setattr(inspection_workflow, "utcnow", lambda: midnight + timedelta(hours=2))
    revise = {"decision": "false-positive", "version": 1, "idempotencyKey": "b"}
    assert client.post(review_path, headers=headers, json=revise).status_code == 200
    assert client.get(path, headers=headers, params={"errorType": "extra"}).json()["total"] == 0


def test_live_summary_and_unconfirmed_queue_use_independent_date_ranges(
    pharmacy_api, test_engine, monkeypatch
):
    client, pharmacy, first_device, other_pharmacy, other_device = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    feed = f"{base}/inspection-feed"
    midnight = datetime(2026, 12, 17, 15, tzinfo=UTC)
    now = midnight + timedelta(hours=1)
    monkeypatch.setattr(inspection_feed, "utcnow", lambda: now)
    with sessionmaker(test_engine, expire_on_commit=False)() as db:
        account_id = db.scalar(select(Account.id).where(Account.email == "manager@example.com"))
        second_device = Device(pharmacy_id=pharmacy.id, name="Device 2")
        idle_device = Device(pharmacy_id=pharmacy.id, name="Idle")
        db.add_all([second_device, idle_device])
        db.flush()
        sessions = [
            InspectionSession(device_id=device_id, started_by=account_id)
            for device_id in (first_device.id, second_device.id, other_device.id)
        ]
        db.add_all(sessions)
        db.flush()
        old = Pouch(
            session_id=sessions[0].id,
            sequence_number=1,
            status=PouchStatus.UNREADABLE,
            captured_at=midnight - timedelta(days=40),
            received_at=now,
        )
        anomaly = Pouch(
            session_id=sessions[0].id,
            sequence_number=2,
            status=PouchStatus.ANOMALY,
            detected_count=2,
            expected_count=3,
            captured_at=midnight,
        )
        legacy = Pouch(
            session_id=sessions[0].id,
            sequence_number=3,
            status=PouchStatus.LEARNING,
            detected_count=3,
            received_at=midnight + timedelta(seconds=1),
        )
        current = Pouch(
            session_id=sessions[1].id,
            sequence_number=1,
            status=PouchStatus.UNREADABLE,
            captured_at=midnight + timedelta(seconds=2),
        )
        checked = Pouch(
            session_id=sessions[1].id,
            sequence_number=2,
            status=PouchStatus.ANOMALY,
            detected_count=4,
            captured_at=midnight + timedelta(seconds=3),
            reviewed_at=now,
        )
        next_day = Pouch(
            session_id=sessions[1].id,
            sequence_number=3,
            status=PouchStatus.MATCH,
            detected_count=3,
            captured_at=midnight + timedelta(days=1),
        )
        foreign = Pouch(
            session_id=sessions[2].id,
            sequence_number=1,
            status=PouchStatus.UNREADABLE,
            captured_at=midnight + timedelta(seconds=4),
        )
        db.add_all([old, anomaly, legacy, current, checked, next_day, foreign])
        db.commit()

    assert client.get(f"{feed}/summary").status_code == 401
    assert (
        client.get(
            f"/api/v1/pharmacies/{other_pharmacy.id}/inspection-feed/unconfirmed", headers=headers
        ).status_code
        == 404
    )
    snapshot = client.get(f"{feed}/snapshot", headers=headers, params={"limit": 1}).json()
    assert len(snapshot["inspections"]) == 1
    assert [item["id"] for item in snapshot["unconfirmed"]["items"]] == [
        str(current.id),
        str(anomaly.id),
        str(old.id),
    ]
    assert snapshot["unconfirmedCount"] == 3
    assert snapshot["summary"]["day"] == "2026-12-18"
    assert snapshot["summary"]["pharmacy"] == {
        "todayCount": 4,
        "todaySuspectedCount": 2,
        "unconfirmedCount": 3,
        "unconfirmedUnreadableCount": 2,
    }
    by_device = {item["deviceId"]: item for item in snapshot["summary"]["devices"]}
    assert by_device[str(first_device.id)]["unconfirmedCount"] == 2
    assert by_device[str(second_device.id)]["todayCount"] == 2
    assert by_device[str(idle_device.id)]["todayCount"] == 0

    queue = f"{feed}/unconfirmed"
    first = client.get(queue, headers=headers, params={"limit": 1}).json()
    assert first["nextAfterId"] == str(current.id)
    review = client.post(
        f"{base}/inspections/{current.id}/judgment",
        headers=headers,
        json={"decision": "false-positive", "version": 0, "idempotencyKey": "queue-cursor"},
    )
    assert review.status_code == 200
    rest = client.get(queue, headers=headers, params={"afterId": first["nextAfterId"]}).json()
    assert [item["id"] for item in rest["items"]] == [str(anomaly.id), str(old.id)]
    assert rest["nextAfterId"] is None
    assert (
        client.get(queue, headers=headers, params={"afterId": str(foreign.id)}).status_code == 404
    )
    filtered = client.get(queue, headers=headers, params={"deviceId": str(second_device.id)}).json()
    assert filtered == {"items": [], "nextAfterId": None}

    now = midnight + timedelta(days=1)
    refreshed = client.get(f"{feed}/summary", headers=headers)
    assert refreshed.headers["cache-control"] == "no-store"
    assert refreshed.json()["day"] == "2026-12-19"
    assert refreshed.json()["pharmacy"] == {
        "todayCount": 1,
        "todaySuspectedCount": 0,
        "unconfirmedCount": 2,
        "unconfirmedUnreadableCount": 1,
    }


def test_postgres_feed_hides_uncommitted_events_and_orders_concurrent_writes(
    pharmacy_api, test_engine, monkeypatch
):
    if test_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL row locks are required")
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": session},
        ).status_code
        == 201
    )
    route = f"{base}/inspection-sessions/{session}/pouches"
    feed = f"{base}/inspection-feed/events"
    staged = Event()
    second_attempt = Event()
    release = Event()
    append_original = inspection_routes.append_feed
    lock_original = inspection_routes.lock_feed

    def hold_first_write(db, locked_pharmacy, *, changes=(), sessions=()):
        append_original(db, locked_pharmacy, changes=changes, sessions=sessions)
        if changes[0][1].sequence_number == 1:
            db.flush()
            staged.set()
            assert release.wait(10)

    def track_second_lock(db, pharmacy_id):
        if staged.is_set():
            second_attempt.set()
        return lock_original(db, pharmacy_id)

    monkeypatch.setattr(inspection_routes, "append_feed", hold_first_write)
    monkeypatch.setattr(inspection_routes, "lock_feed", track_second_lock)

    def capture(number):
        return client.post(
            route, headers=headers, json={"sequence_number": number, "detected_count": 3}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(capture, 1)
        try:
            assert staged.wait(5)
            second = pool.submit(capture, 2)
            assert second_attempt.wait(5)
            page = client.get(feed, headers=headers, params={"afterSeq": 1}).json()
            assert page == {"events": [], "nextSeq": 1, "hasMore": False}
            assert not second.done()
        finally:
            release.set()
        assert first.result(timeout=5).status_code == 201
        assert second.result(timeout=5).status_code == 201
    events = client.get(feed, headers=headers, params={"afterSeq": 1}).json()["events"]
    assert [(event["seq"], event["inspection"]["sequenceNumber"]) for event in events] == [
        (2, 1),
        (3, 2),
    ]


def test_inspection_feed_rolls_back_failed_capture_and_reuses_its_cursor(pharmacy_api, monkeypatch):
    client, pharmacy, device, _, _ = pharmacy_api
    headers = login(client)
    base = f"/api/v1/pharmacies/{pharmacy.id}"
    session = str(uuid4())
    assert (
        client.post(
            f"{base}/devices/{device.id}/inspection-sessions",
            headers=headers,
            json={"session_id": session},
        ).status_code
        == 201
    )
    route = f"{base}/inspection-sessions/{session}/pouches"
    feed = f"{base}/inspection-feed/events"
    body = {"sequence_number": 1, "detected_count": 3}
    append_original = inspection_routes.append_feed

    def fail_before_commit(db, locked_pharmacy, **kwargs):
        append_original(db, locked_pharmacy, **kwargs)
        db.flush()
        raise RuntimeError("test failure before commit")

    with monkeypatch.context() as patch:
        patch.setattr(inspection_routes, "append_feed", fail_before_commit)
        with pytest.raises(RuntimeError, match="test failure before commit"):
            client.post(route, headers=headers, json=body)

    assert client.get(route, headers=headers).json() == []
    assert client.get(feed, headers=headers, params={"afterSeq": 1}).json()["events"] == []
    assert client.post(route, headers=headers, json=body).status_code == 201
    events = client.get(feed, headers=headers, params={"afterSeq": 1}).json()["events"]
    assert [(event["seq"], event["type"]) for event in events] == [(2, "inspection.created")]
