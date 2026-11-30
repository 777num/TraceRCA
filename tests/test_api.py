from fastapi.testclient import TestClient

from tracerca.api import create_app
from tracerca.service import Settings


def test_local_dashboard_resources_are_not_cached_across_code_updates(tmp_path):
    with TestClient(create_app(Settings(db_path=str(tmp_path / "assets.db")))) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert home.headers["cache-control"] == "no-store"
        # Query versions invalidate resources cached by older deliveries without this header.
        assert "/static/app.js?v=" in home.text
        for path in ("/static/app.js?v=20261129-audit", "/static/styles.css"):
            asset = client.get(path)
            assert asset.status_code == 200
            assert asset.headers["cache-control"] == "no-store"


def test_complete_http_flow_and_cursor_stream(tmp_path):
    app = create_app(Settings(db_path=str(tmp_path / "api.db")))
    with TestClient(app) as client:
        assert client.get("/api/health").json()["live_enabled"] is False
        seeded = client.post("/api/demo/seed")
        assert seeded.status_code == 201, seeded.text
        ids = seeded.json()
        assert ids["comparison"]["gate"] == "fail"
        run_id = ids["run_ids"][0]
        run = client.get(f"/api/runs/{run_id}").json()
        assert client.get(f"/api/runs/{run_id}/diagnosis").json()["task_status"] == "passed"
        assert client.get("/api/runs", params={"q": "' OR 1=1 --"}).json()["total"] == 0
        assert client.post("/api/runs", json=run).status_code == 409
        assert client.get(f"/api/runs/{run_id}/export").json()["id"] == run_id
        events = client.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": "1"})
        assert events.status_code == 200 and "event: done" in events.text
        assert "id: 1\n" not in events.text
        assert (
            client.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": "bad"}).status_code
            == 400
        )
        assert client.get("/api/runs/not-found").status_code == 404
        assert client.post("/api/capture", json={"runner": "demo", "live": True}).status_code == 422
        assert (
            client.post(f"/api/runs/{run_id}/diagnose", json={"use_llm": True}).status_code == 400
        )
        assert client.get(
            "/api/comparisons",
            params={"baseline": ids["baseline_id"], "candidate": ids["candidate_id"]},
        ).json()["regressions"]
        assert client.get("/api/stats").json()["approved_cases"] == 2
    # Lifespan closes the connection; a new app can read the same data after restart.
    with TestClient(create_app(Settings(db_path=str(tmp_path / "api.db")))) as client:
        assert client.get(f"/api/runs/{run_id}").json()["id"] == run_id


def test_import_redacts_credentials_and_validation_does_not_echo_inputs(tmp_path):
    with TestClient(create_app(Settings(db_path=str(tmp_path / "redact.db")))) as client:
        response = client.post(
            "/api/runs",
            json={
                "question": "test",
                "metadata": {"api_key": "private-key-test", "Authorization": "Bearer fake-secret"},
            },
        )
        assert response.status_code == 201
        assert "private-key-test" not in response.text
        assert "fake-secret" not in response.text
        assert response.json()["source"] == "imported"
        claimed = client.post("/api/runs", json={"question": "declared live", "source": "live"})
        assert claimed.json()["source"] == "imported"
        assert claimed.json()["metadata"]["claimed_source"] == "live"
        bad = client.post("/api/capture", json={"runner": "private-key-test"})
        assert bad.status_code == 422 and "private-key-test" not in bad.text


def test_optional_runner_dependency_error_is_actionable(tmp_path, monkeypatch):
    async def missing_dependencies(*args, **kwargs):
        raise RuntimeError(
            "RelyQuery integration dependencies are missing; use its locked environment"
        )

    monkeypatch.setattr("tracerca.runners.execute", missing_dependencies)
    with TestClient(create_app(Settings(db_path=str(tmp_path / "optional.db")))) as client:
        response = client.post("/api/capture", json={"runner": "relyquery"})
        assert response.status_code == 503
        assert "locked environment" in response.json()["detail"]
