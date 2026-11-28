from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

URL = "/api/v1/trigger-council"


def test_http_websocket_and_duplicate_guard(alert) -> None:
    payload = alert.model_dump(mode="json")
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        with client.websocket_connect("/ws/recommendations") as socket:
            first = client.post(URL, json=payload)
            assert first.status_code == 200
            assert first.headers["X-Council-Status"] == "new"
            assert socket.receive_json() == first.json()

            again = client.post(URL, json=payload)
            assert again.headers["X-Council-Status"] == "duplicate"
            assert again.json() == first.json()

            forced = client.post(URL, params={"force": "true"}, json=payload)
            assert forced.headers["X-Council-Status"] == "forced"
            # The duplicate was not broadcast, so the next frame is the forced run.
            assert socket.receive_json() == forced.json()

        unicode_alert = {**payload, "alert_id": "ALT-é\n中", "chamber_id": "X"}
        assert client.post(URL, json=unicode_alert).status_code == 200


def test_invalid_numbers_are_rejected(alert) -> None:
    body = alert.model_dump_json().replace("2.45", "NaN")
    with TestClient(app) as client:
        response = client.post(URL, content=body, headers={"content-type": "application/json"})
        assert response.status_code == 422
