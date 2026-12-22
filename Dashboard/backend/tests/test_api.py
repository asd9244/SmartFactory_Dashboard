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

    def set_paused(self, paused):
        if not self.connected:
            raise ConnectionError("끊김")
        self.sent.append({"paused": paused})

    def send_fault(self, payload):
        if not self.connected:
            raise ConnectionError("끊김")
        self.sent.append(payload)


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


@pytest.mark.parametrize("paused", [True, False])
def test_pause_and_resume(client, paused):
    r = client.post("/api/sim/pause", json={"paused": paused})
    assert r.status_code == 202
    assert app.state.commander.sent == [{"paused": paused}]


def test_pause_broker_down(client):
    app.state.commander.connected = False
    assert client.post("/api/sim/pause", json={"paused": True}).status_code == 503


def test_set_speed_broker_down(client):
    app.state.commander.connected = False
    assert client.post("/api/sim/speed", json={"speed": 20}).status_code == 503


@pytest.mark.parametrize("machine,kind", [("M-01", "bearing"), ("G-01", "cooling"), ("L-01", "breakdown"),
                                          ("Q-01", "breakdown")])
def test_inject_fault_sends_command(client, machine, kind):
    r = client.post("/api/control/fault", json={"machine": machine, "kind": kind})
    assert r.status_code == 202
    sent = app.state.commander.sent[-1]
    assert sent["machine"] == machine and sent["kind"] == kind and sent["cmd_id"] == r.json()["cmd_id"]


@pytest.mark.parametrize("machine,kind,code", [("L-01", "bearing", 400), ("M-01", "cooling", 400),
                                               ("G-01", "nope", 400), ("X-9", "breakdown", 404)])
def test_inject_fault_rejects_wrong_machine_or_kind(client, machine, kind, code):
    assert client.post("/api/control/fault", json={"machine": machine, "kind": kind}).status_code == code
    assert app.state.commander.sent == []


def test_inject_fault_broker_down(client):
    app.state.commander.connected = False
    assert client.post("/api/control/fault", json={"machine": "L-01", "kind": "breakdown"}).status_code == 503


@pytest.mark.parametrize("body", [{"customer": "a", "product": "Z", "qty": 10, "due_days": 2},
                                  {"customer": "a", "product": "A", "qty": 0, "due_days": 2},
                                  {"customer": "", "product": "A", "qty": 10, "due_days": 2},
                                  {"customer": "a", "product": "A", "qty": 10, "due_days": 0}])
def test_add_order_rejects_bad_input(client, body):
    assert client.post("/api/orders", json=body).status_code in (400, 422)


def test_live_websocket_pushes_clock_and_machines(client):
    app.state.repo.machine_states = lambda: [{"machine_id": "L-01", "ts": T0, "state": "BREAKDOWN",
                                              "wo_id": None, "cause": "random"}]
    app.state.repo.open_work_orders = lambda: {"L-01": 2}
    with client.websocket_connect("/api/ws/live") as ws:
        msg = ws.receive_json()
    assert msg["clock"]["factory_ts"].startswith("2026-12-01T06:10")
    m = {x["id"]: x for x in msg["machines"]}
    assert m["L-01"]["state"] == "BREAKDOWN" and m["L-01"]["cause"] == "random" and m["L-01"]["open_work_orders"] == 2
    assert len(msg["machines"]) == 6


# ---- 오류 기록(결정 0029): 실제 DB ----
@pytest.mark.skipif(not __import__("conftest").ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 시험 건너뜀")
def test_errors_from_pg_filter_and_counts():
    import psycopg

    from backend.repo import PgRepo
    from conftest import fresh_db
    with fresh_db("factory_test_err") as url:
        with psycopg.connect(url) as conn:
            for i, (svc, lv, rep) in enumerate([("backend", "WARNING", 0), ("backend", "ERROR", 4),
                                                 ("simulator", "CRITICAL", 0)]):
                conn.execute("INSERT INTO error_log (real_ts, service, level, logger, message, repeat) "
                             "VALUES (now() - %s * interval '1 minute', %s, %s, 'x', %s, %s)", (i, svc, lv, f"m{i}", rep))
            conn.execute("INSERT INTO error_log (real_ts, service, level, logger, message) "
                         "VALUES (now() - interval '3 days', 'backend', 'ERROR', 'x', 'old')")
            conn.commit()
        repo = PgRepo(url, last_seq=4)
        try:
            assert [r["message"] for r in repo.errors(10)] == ["m0", "m1", "m2", "old"]
            assert [r["message"] for r in repo.errors(10, min_level="ERROR")] == ["m1", "m2", "old"]
            assert [r["message"] for r in repo.errors(10, service="simulator")] == ["m2"]
            counts = {(c["service"], c["level"]): int(c["n"]) for c in repo.error_counts(24)}
            assert counts == {("backend", "WARNING"): 1, ("backend", "ERROR"): 5, ("simulator", "CRITICAL"): 1}
        finally:
            repo.close()


def test_viewer_heartbeat(client):
    """화면의 "보고 있음" 신호(결정 0034). 간격과 멈춤 기준은 /api/sim으로 화면에 알린다."""
    app.state.viewer._last_seen -= 1000
    assert client.post("/api/viewer/heartbeat").status_code == 204
    assert app.state.viewer.idle_s() < 5
    sim = client.get("/api/sim").json()
    assert sim["heartbeat_s"] == 30 and sim["idle_pause_s"] == 300
