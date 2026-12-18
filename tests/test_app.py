import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from app.schemas.inspection import ReceivePouchRequest
from app.schemas.inspection_workflow import JudgmentInput


def test_environment_overrides_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('MEDILUX_APP_NAME="File settings"\n', encoding="utf-8")
    monkeypatch.setenv("MEDILUX_APP_NAME", "Environment settings")
    monkeypatch.setenv("MEDILUX_CORS_ORIGINS", '["http://localhost:5173/"]')

    settings = Settings(_env_file=env_file)

    assert settings.app_name == "Environment settings"
    assert settings.cors_origins == ["http://localhost:5173"]


@pytest.mark.parametrize(
    "origin", ["*", "http://localhost:5173/path", "http://user:pass@localhost:5173"]
)
def test_invalid_cors_origins_fail_at_startup(origin):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, cors_origins=[origin])


def test_frontend_can_read_health_and_api_schema():
    settings = Settings(_env_file=None, cors_origins=["http://localhost:5173"])
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert "/api/v1/health" in client.get("/openapi.json").json()["paths"]


def test_swagger_describes_browser_session_and_judgment_contract():
    with TestClient(create_app(Settings(_env_file=None, database_url=None))) as client:
        assert "/openapi.json" in client.get("/docs").text
        schema = client.get("/openapi.json").json()

    paths = schema["paths"]
    assert "content" not in paths["/api/v1/auth/logout"]["post"]["responses"]["204"]
    assert any(
        requirement.get("APIKeyCookie") == []
        for requirement in paths["/api/v1/auth/session"]["get"]["security"]
    )
    base = "/api/v1/pharmacies/{pharmacy_id}"
    events = paths[f"{base}/inspection-feed/events"]["get"]
    assert any(parameter["name"] == "afterSeq" for parameter in events["parameters"])
    assert events["responses"]["409"]["content"]["application/json"]["example"] == {
        "detail": "inspection_feed_cursor_ahead"
    }
    assert f"{base}/inspection-feed/summary" in paths
    queue = paths[f"{base}/inspection-feed/unconfirmed"]["get"]
    assert {item["name"] for item in queue["parameters"]} == {
        "pharmacy_id",
        "limit",
        "deviceId",
        "afterId",
    }
    judgment = paths[f"{base}/inspections/{{pouch_id}}/judgment"]["post"]
    examples = judgment["requestBody"]["content"]["application/json"]["examples"]
    assert {JudgmentInput.model_validate(item["value"]).decision for item in examples.values()} == {
        "error",
        "false-positive",
    }
    conflict = judgment["responses"]["409"]["content"]["application/json"]["schema"]["anyOf"]
    assert {item["$ref"].split("/")[-1] for item in conflict} == {
        "JudgmentConflict",
        "JudgmentKeyConflict",
    }
    assert {key["name"] for key in paths[f"{base}/inspections"]["get"]["parameters"]} >= {
        "period",
        "deviceId",
        "aiResult",
        "decision",
        "errorType",
        "unconfirmedOnly",
        "page",
        "pageSize",
    }
    image = paths[f"{base}/inspections/{{pouch_id}}/images/{{view}}"]["get"]
    assert image["responses"]["200"]["content"]["image/png"]["schema"]["format"] == "binary"
    request_schema = schema["components"]["schemas"]["ReceivePouchRequest"]
    assert {"captured_at", "captures"} <= request_schema["properties"].keys()
    examples = [ReceivePouchRequest.model_validate(item) for item in request_schema["examples"]]
    assert any(capture.image_base64 for item in examples for capture in item.captures)
    heartbeat = paths[f"{base}/devices/{{device_id}}/heartbeat"]["post"]
    assert heartbeat["security"] == [{"EdgeBearer": []}]
    pouch = paths[f"{base}/inspection-sessions/{{session_id}}/pouches"]["post"]
    assert {entry for requirement in pouch["security"] for entry in requirement} == {
        "EdgeBearer",
        "HTTPBearer",
        "APIKeyCookie",
    }


def test_unlisted_origin_fails_cors_preflight():
    with TestClient(create_app(Settings(_env_file=None, cors_origins=[]))) as client:
        response = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://unlisted.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert response.status_code == 400
        assert "access-control-allow-origin" not in response.headers


def test_docs_can_be_disabled_without_disabling_health():
    settings = Settings(_env_file=None, docs_enabled=False)
    with TestClient(create_app(settings)) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404
        assert client.get("/api/v1/health").status_code == 200
