from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app import app

T0 = datetime.fromisoformat("2026-12-01T06:00:00+09:00")


class FakeRepo:
    def __init__(self):
        self.data = [(T0 + timedelta(minutes=i), 1.0 + i / 100) for i in range(1, 11)]
        self.has_clock = True

    def sensors(self, machine_id, metric, since, limit):
        rows = [p for p in self.data if since is None or p[0] > since]
        return rows[-limit:]

    def clock(self):
        return (T0 + timedelta(minutes=10), 60.0, datetime.now()) if self.has_clock else None

    def ping(self):
        return True


class FakeCommander:
    def __init__(self):
        self.sent = []
        self.connected = True

    def set_speed(self, speed):
        if not self.connected:
            raise ConnectionError("끊김")
        self.sent.append(speed)


@pytest.fixture
def client():
    app.state.repo = FakeRepo()
    app.state.commander = FakeCommander()
    app.state.start_mes_loop = False
    with TestClient(app) as c:
        yield c
    del app.state.repo, app.state.commander, app.state.start_mes_loop


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "db": True}


def test_machines(client):
    body = client.get("/api/machines").json()
    assert [m["id"] for m in body] == ["L-01", "L-02", "M-01", "M-02", "G-01", "Q-01"]
    assert {s["metric"] for s in body[0]["sensors"]} == {"vibration_rms", "spindle_current", "spindle_temp"}
    assert {s["metric"] for s in body[4]["sensors"]} == {"vibration_rms", "current", "coolant_temp"}
    assert [s["metric"] for s in body[5]["sensors"]] == ["diameter"]


def test_sensors(client):
    body = client.get("/api/machines/L-01/sensors", params={"metric": "vibration_rms"}).json()
    assert len(body) == 10
    assert body[0]["ts"] < body[-1]["ts"]


def test_sensors_since_and_limit(client):
    since = (T0 + timedelta(minutes=7)).isoformat()
    body = client.get("/api/machines/L-01/sensors", params={"metric": "vibration_rms", "since": since}).json()
    assert len(body) == 3
    body = client.get("/api/machines/L-01/sensors", params={"metric": "vibration_rms", "limit": 2}).json()
    assert len(body) == 2


def test_sensors_unknown(client):
    assert client.get("/api/machines/X-99/sensors", params={"metric": "vibration_rms"}).status_code == 404
    assert client.get("/api/machines/L-01/sensors", params={"metric": "nope"}).status_code == 404


def test_clock_in_factory_timezone(client):
    body = client.get("/api/clock").json()
    assert body["factory_ts"] == "2026-12-01T06:10:00+09:00"
    assert body["speed"] == 60.0


def test_clock_missing(client):
    app.state.repo.has_clock = False
    assert client.get("/api/clock").status_code == 503


def test_sim_settings(client):
    body = client.get("/api/sim").json()
    assert body["speed_options"] == [10, 20, 30, 60]
    assert body["handover_min"] == 30
    assert [(s["name"], s["start"], s["hours"]) for s in body["shifts"]] == [("주간", "08:00", 12), ("야간", "20:00", 12)]


@pytest.mark.parametrize("speed", [10, 20, 30, 60])
def test_set_speed_allowed(client, speed):
    r = client.post("/api/sim/speed", json={"speed": speed})
    assert r.status_code == 202
    assert app.state.commander.sent == [speed]


@pytest.mark.parametrize("speed", [0, 1, 15, 45, 120])
def test_set_speed_rejected(client, speed):
    r = client.post("/api/sim/speed", json={"speed": speed})
    assert r.status_code == 400
    assert app.state.commander.sent == []


def test_set_speed_broker_down(client):
    app.state.commander.connected = False
    assert client.post("/api/sim/speed", json={"speed": 20}).status_code == 503
