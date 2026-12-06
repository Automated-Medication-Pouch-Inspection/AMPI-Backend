from collections.abc import Iterator
from datetime import timedelta
from os import environ
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import SESSION_COOKIE, digest_token, password_hasher
from app.core.config import Settings
from app.core.patterns import learn_pattern
from app.db.connection import postgres_url
from app.db.models import Account, Base, Device, LoginSession, Membership, Pharmacy, Role, utcnow
from app.main import create_app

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
    closed = client.post(f"{session}/close", headers=headers).json()
    assert closed["pattern_status"] == "unconfirmed"
    recorded = client.get(pouches, headers=headers).json()
    assert [(item["detected_count"], item["status"]) for item in recorded] == [
        (0, "pattern_unconfirmed"),
        (None, "unreadable"),
    ]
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
