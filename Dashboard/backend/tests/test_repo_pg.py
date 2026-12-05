"""DB 통합 테스트: 실제 시뮬레이터 결과를 DB에 넣고, SQL로 계산한 값이 시뮬레이터에서 직접 센 값과 같은지 본다.

TEST_DATABASE_URL(관리용 DB 주소, 예: postgresql://factory:factory@localhost:5432/postgres)이 있을 때만 돈다.
그 서버에 factory_test DB를 새로 만들고 끝나면 지운다. 공장 DB는 건드리지 않는다.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest

ADMIN_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 통합 테스트 건너뜀")

if ADMIN_URL:
    import psycopg
    from psycopg.conninfo import make_conninfo
    from fastapi.testclient import TestClient

    from backend.app import app
    from backend.repo import PgRepo
    from backend.service import MesService
    from simulator import config
    from simulator.core import Factory, ListSink
    from simulator.mqtt_io import parse_workorder

    CFG = config.load()

DAYS = 3
INIT_SQL = Path(__file__).resolve().parents[2] / "db" / "init.sql"


class Collect:
    def __init__(self):
        self.sent = []

    def send_work_order(self, machine_id, payload):
        self.sent.append(payload)

    def set_speed(self, speed):
        pass


@pytest.fixture(scope="module")
def world():
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS factory_test WITH (FORCE)")
        c.execute("CREATE DATABASE factory_test")
    url = make_conninfo(ADMIN_URL, dbname="factory_test")
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(INIT_SQL.read_text(encoding="utf-8"))

    repo = PgRepo(url, last_seq=len(CFG.processes))
    cmd = Collect()
    svc = MesService(CFG, repo, cmd)
    sink = ListSink()
    factory = Factory(CFG, sink)
    # 실시간 모드와 같은 순서: 매일 08:00에 주문 -> 계획 -> 하달 -> 시뮬레이터가 받아서 수행
    for day in range(DAYS):
        factory.run_until(day * 1440)
        before = len(cmd.sent)
        svc.tick(CFG.start_time + timedelta(days=day))
        for p in cmd.sent[before:]:
            factory.submit(parse_workorder(json.dumps(p).encode()))
    end_min = DAYS * 1440
    factory.run_until(end_min)
    end = CFG.factory_time(end_min)

    # 수집기가 하는 일을 흉내: 이벤트를 machine_event에, 공장 시각을 sim_clock에
    with psycopg.connect(url, autocommit=True) as c:
        c.cursor().executemany(
            "INSERT INTO machine_event (ts, machine_id, event_type, event_id, wo_id, lot_id, data) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [(CFG.factory_time(e.t), e.machine, e.type, f"t-{i}", e.data.get("wo_id"), e.data.get("lot_id"),
              json.dumps(e.data, ensure_ascii=False)) for i, e in enumerate(sink.events)])
        c.execute("INSERT INTO sim_clock (id, factory_ts, speed) VALUES (1, %s, 60)", (end,))

    app.state.repo, app.state.commander, app.state.start_mes_loop = repo, cmd, False
    with TestClient(app) as client:
        yield {"repo": repo, "sink": sink, "client": client, "end": end, "end_min": end_min, "sent": cmd.sent}
    del app.state.repo, app.state.commander, app.state.start_mes_loop
    repo.close()
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS factory_test WITH (FORCE)")


def test_every_work_order_was_dispatched_once(world):
    wos = world["client"].get("/api/work-orders", params={"limit": 2000}).json()
    assert len(wos) == len(world["sent"]) == DAYS * 16
    assert all(w["dispatched_ts"] for w in wos)
    assert len({p["wo_id"] for p in world["sent"]}) == len(world["sent"])


def test_work_order_progress_matches_simulator(world):
    produced = Counter(e.data["wo_id"] for e in world["sink"].events if e.type == "part_done")
    done = {e.data["wo_id"] for e in world["sink"].events if e.type == "wo_done"}
    for w in world["client"].get("/api/work-orders", params={"limit": 2000}).json():
        assert w["produced"] == produced[w["wo_id"]], w["wo_id"]
        assert (w["status"] == "DONE") == (w["wo_id"] in done)
        assert w["progress"] == pytest.approx(produced[w["wo_id"]] / w["qty"])


def test_lot_progress_and_defects_match_simulator(world):
    ev = world["sink"].events
    steps = Counter(e.data["lot_id"] for e in ev if e.type == "wo_done")
    failed = Counter(e.data["lot_id"] for e in ev if e.type == "part_done" and e.data.get("pass") is False)
    inspected = Counter(e.data["lot_id"] for e in ev if e.type == "part_done" and "pass" in e.data)
    lots = world["client"].get("/api/lots", params={"limit": 1000}).json()
    assert len(lots) == DAYS * 4
    for lt in lots:
        assert lt["steps_done"] == steps[lt["lot_id"]]
        assert lt["failed"] == failed[lt["lot_id"]]
        assert lt["good"] == inspected[lt["lot_id"]] - failed[lt["lot_id"]]
        assert (lt["status"] == "DONE") == (steps[lt["lot_id"]] == 4)
    assert sum(lt["status"] == "DONE" for lt in lots) >= 4      # 첫날 LOT은 3일 안에 끝난다


def test_lot_trace(world):
    lot_id = "T20261201-01-L1"
    body = world["client"].get(f"/api/lots/{lot_id}").json()
    assert body["lot"]["material_lot"] == "RB-20261201-01"
    assert [w["process"] for w in body["work_orders"]] == ["선반", "밀링", "연마", "검사"]
    machines = {e.data["seq"]: e.machine for e in world["sink"].events
                if e.type == "wo_start" and e.data["lot_id"] == lot_id}
    assert [w["machine_id"] for w in body["work_orders"]] == [machines[s] for s in (1, 2, 3, 4)]
    fails = sorted(e.data["piece"] for e in world["sink"].events
                   if e.type == "part_done" and e.data.get("lot_id") == lot_id and e.data.get("pass") is False)
    assert [p["piece"] for p in body["failed_pieces"]] == fails
    assert world["client"].get("/api/lots/NOPE").status_code == 404


def _minutes_by_state(events, machine, t0, t1):
    """시뮬레이터 이벤트에서 직접 센 상태별 시간(분). SQL·oee.py와 따로 만든 계산."""
    ch = [(e.t, e.data["state"]) for e in events if e.type == "state" and e.machine == machine]
    out = Counter()
    for i, (t, s) in enumerate(ch):
        nxt = ch[i + 1][0] if i + 1 < len(ch) else t1
        a, b = max(t, t0), min(nxt, t1)
        if b > a:
            out[s] += b - a
    return out


def test_oee_matches_direct_count(world):
    end_min, sink = world["end_min"], world["sink"]
    t0 = end_min - 1440
    body = {r["machine_id"]: r for r in world["client"].get("/api/oee", params={"hours": 24}).json()}
    assert set(body) == {m.id for m in CFG.machines}
    procs = {m.id: m.process for m in CFG.machines}
    passed = {(e.data["lot_id"], e.data["piece"]): e.data["pass"] for e in sink.events
              if e.type == "part_done" and "pass" in e.data}
    for m, r in body.items():
        mins = _minutes_by_state(sink.events, m, t0, end_min)
        planned = 1440 - mins["HANDOVER"] - mins["OFF"]
        assert r["planned_min"] == pytest.approx(planned, abs=1e-6)
        assert r["run_min"] == pytest.approx(mins["RUN"], abs=1e-6)
        assert r["availability"] == pytest.approx(mins["RUN"] / planned)
        parts = [e for e in sink.events if e.type == "part_done" and e.machine == m and t0 < e.t <= end_min]
        assert r["produced"] == len(parts)
        std = sum(CFG.std_time(e.data["product"], procs[m]) for e in parts)
        assert r["performance"] == pytest.approx(std / mins["RUN"])
        checked = [passed[(e.data["lot_id"], e.data["piece"])] for e in parts if (e.data["lot_id"], e.data["piece"]) in passed]
        assert r["inspected"] == len(checked) and r["good"] == sum(checked)
    # 연마(병목)는 선반보다 가동률이 높다
    assert body["G-01"]["availability"] > body["L-01"]["availability"]


def test_machine_status_is_last_state(world):
    last = {}
    for e in world["sink"].events:
        if e.type == "state":
            last[e.machine] = e.data["state"]
    body = world["client"].get("/api/machines/status").json()
    assert {s["id"]: s["state"] for s in body} == last
