"""DB 통합 테스트: 실제 시뮬레이터와 MES·ERP를 함께 돌려 DB에 넣고, API 값이 시뮬레이터에서 직접 센 값과 같은지 본다.

TEST_DATABASE_URL(관리용 DB 주소, 예: postgresql://factory:factory@localhost:5432/postgres)이 있을 때만 돈다.
그 서버에 factory_test DB를 새로 만들고 끝나면 지운다. 공장 DB는 건드리지 않는다.
실시간 모드처럼 30분(공장 시간)마다: 시뮬레이터 진행 -> 이벤트 저장(수집기 흉내) -> MES·ERP 처리 -> 하달.
4일째 08:00에 M-01 베어링 마모를 넣고, 5일째 12:00에 G-01 돌발 고장을 넣는다.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime

import pytest

from conftest import ADMIN_URL, fresh_db
from simulator.core import FaultCommand

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 통합 테스트 건너뜀")

if ADMIN_URL:
    import psycopg
    from fastapi.testclient import TestClient

    from backend.app import app
    from backend.repo import PgRepo
    from backend.service import MesService
    from simulator import config
    from simulator.core import Factory, ListSink
    from simulator.mqtt_io import parse_workorder

    CFG = config.load()

DAYS = 8
STEP = 30
INJECT = {3 * 1440: FaultCommand("t1", "M-01", "bearing"), 4 * 1440 + 240: FaultCommand("t2", "G-01", "breakdown")}


class Collect:
    def __init__(self):
        self.sent = []

    def send_work_order(self, machine_id, payload):
        self.sent.append(payload)

    def set_speed(self, speed):
        pass


@pytest.fixture(scope="module")
def world():
    with fresh_db("factory_test") as url:
        repo = PgRepo(url, last_seq=len(CFG.processes))
        cmd = Collect()
        svc = MesService(CFG, repo, cmd)
        sink = ListSink()
        factory = Factory(CFG, sink)
        conn = psycopg.connect(url, autocommit=True)
        done = 0
        min_stock = {}
        waits_seen = []
        for t in range(0, DAYS * 1440 + 1, STEP):
            factory.run_until(t)
            if t in INJECT:
                assert factory.inject(INJECT[t])
            new = sink.events[done:]
            conn.cursor().executemany(
                "INSERT INTO machine_event (ts, machine_id, event_type, event_id, wo_id, lot_id, data) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [(CFG.factory_time(e.t), e.machine, e.type, f"t-{done + i}", e.data.get("wo_id"), e.data.get("lot_id"),
                  json.dumps(e.data, ensure_ascii=False)) for i, e in enumerate(new)])
            done = len(sink.events)
            now = CFG.factory_time(t)
            conn.execute("INSERT INTO sim_clock (id, factory_ts, speed) VALUES (1, %s, 60) "
                         "ON CONFLICT (id) DO UPDATE SET factory_ts = excluded.factory_ts", (now,))
            before = len(cmd.sent)
            svc.tick(now)
            for p in cmd.sent[before:]:
                factory.submit(parse_workorder(json.dumps(p).encode()))
            for mat, st in repo.material_status().items():
                min_stock[mat] = min(min_stock.get(mat, st["stock"]), st["stock"])
            if any(m.state == "BREAKDOWN" for m in factory.machines.values()):
                waits_seen += [(t, f.wait) for f in svc.order_forecasts(now).values() if f.wait]
        conn.close()
        end_min = DAYS * 1440
        app.state.repo, app.state.commander, app.state.start_mes_loop = repo, cmd, False
        with TestClient(app) as client:
            yield {"repo": repo, "sink": sink, "client": client, "end": CFG.factory_time(end_min), "end_min": end_min,
                   "sent": cmd.sent, "url": url, "min_stock": min_stock, "waits": waits_seen}
        del app.state.repo, app.state.commander, app.state.start_mes_loop
        repo.close()


def test_every_work_order_was_dispatched_once(world):
    wos = world["client"].get("/api/work-orders", params={"limit": 2000}).json()
    sent = {p["wo_id"] for p in world["sent"]}
    assert len(sent) == len(world["sent"]) > 60                       # 같은 작업지시를 두 번 보내지 않음
    assert {w["wo_id"] for w in wos if w["dispatched_ts"]} == sent      # 보낸 것만 "하달됨"
    # 5일차: 안 보낸 작업지시는 MES가 쥐고 있다가 설비마다 하나씩 보낸다(scheduling.dispatch_ahead)
    assert all(w["status"] != "DONE" for w in wos if not w["dispatched_ts"])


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
    assert len(lots) >= DAYS * 4
    for lt in lots:
        assert lt["steps_done"] == steps[lt["lot_id"]]
        assert lt["failed"] == failed[lt["lot_id"]]
        assert lt["good"] == inspected[lt["lot_id"]] - failed[lt["lot_id"]]
        assert (lt["status"] == "DONE") == (steps[lt["lot_id"]] == 4)
    assert sum(lt["status"] == "DONE" for lt in lots) >= len(lots) // 2


def test_lot_trace(world):
    lot_id = world["client"].get("/api/lots", params={"limit": 1000}).json()[-1]["lot_id"]   # 가장 먼저 만든 LOT
    body = world["client"].get(f"/api/lots/{lot_id}").json()
    assert body["lot"]["material_lot"].startswith("PO-")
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


# ---- 3일차: 고장, ERP, 납기 예측, 메인 화면, 원가 ----
def _passes_by_order(sink):
    """주문별 합격품 검사 시각(시각 순). LOT ID 앞부분이 주문 ID다."""
    out = defaultdict(list)
    for e in sink.events:
        if e.type == "part_done" and e.data.get("pass") is True:
            out[e.data["lot_id"].rsplit("-", 1)[0]].append(e.t)
    return out


def _last_inspection_by_order(sink):
    """주문별 마지막 검사 시각(합격·불합격 모두)."""
    out = {}
    for e in sink.events:
        if e.type == "part_done" and "pass" in e.data:
            oid = e.data["lot_id"].rsplit("-", 1)[0]
            out[oid] = max(out.get(oid, e.t), e.t)
    return out


def test_injected_faults_happened(world):
    causes = {(e.machine, e.data["cause"]) for e in world["sink"].events if e.type == "breakdown"}
    assert ("M-01", "bearing") in causes and ("G-01", "random") in causes


def test_breakdown_shows_up_as_delay_reason(world):
    kinds = {(w.kind, w.where) for _, w in world["waits"]}
    assert ("breakdown", "M-01") in kinds


def test_orders_ship_when_good_reaches_qty(world):
    orders = world["client"].get("/api/orders", params={"limit": 2000}).json()
    passes = _passes_by_order(world["sink"])
    last = _last_inspection_by_order(world["sink"])
    end = world["end_min"]
    assert len(orders) > 2 * DAYS
    for o in orders:
        created = CFG.minutes_of(__import__("datetime").datetime.fromisoformat(o["created_ts"]))
        need = o["qty"] - o["allocated"]
        if o["shipped_ts"]:
            # 출하 시각 = need번째 합격품 검사 시각
            got = CFG.minutes_of(__import__("datetime").datetime.fromisoformat(o["shipped_ts"]))
            exp = passes[o["order_id"]][need - 1] if need > 0 else created
            if o["allocated"] and o["inspected"] >= o["make_qty"] and o["good"] < o["make_qty"]:
                # 검사를 다 했는데 모자라 완제품 재고로 채운 주문: 마지막 검사 뒤 채운 그 MES 주기에 출하(결정 0017)
                done = last[o["order_id"]]
                assert got == pytest.approx(exp, abs=1e-6) or done - 1e-3 <= got <= done + STEP   # DB 시각은 마이크로초
            else:
                assert got == pytest.approx(exp, abs=1e-6)
            assert o["late"] == (o["margin_hours"] < 0)
        elif created < end - 3 * 1440:
            pytest.fail(f"{o['order_id']}: 3일 넘게 출하 안 됨")
        else:
            assert o["predicted_end"] is not None


def test_material_stock_never_negative_and_lots_use_received_material(world):
    assert all(v >= 0 for v in world["min_stock"].values())
    with psycopg.connect(world["url"]) as c:
        rows = c.execute("SELECT l.lot_id, l.material, l.material_lot, p.material, p.received_ts, l.issued_ts "
                         "FROM product_lot l LEFT JOIN purchase_order p ON p.po_id = l.material_lot "
                         "WHERE l.issued_ts IS NOT NULL").fetchall()
        assert rows
        for lot, mat, po, po_mat, received, issued in rows:
            assert po_mat == mat and received is not None and received <= issued, lot
        pos = c.execute("SELECT count(*) FROM purchase_order WHERE po_id NOT LIKE '%-0000'").fetchone()[0]
    assert pos >= 1                                   # 8일이면 재주문점 아래로 내려가 발주가 나간다
    stock = world["client"].get("/api/stock").json()
    assert {m["material"] for m in stock["materials"]} == set(CFG.raw["materials"])


def test_summary_kpis_match_direct_count(world):
    body = world["client"].get("/api/summary", params={"hours": 48}).json()
    end = world["end_min"]
    t0 = end - 48 * 60
    insp = [e for e in world["sink"].events if e.type == "part_done" and "pass" in e.data and t0 < e.t <= end]
    good = sum(e.data["pass"] for e in insp)
    assert body["inspected"] == len(insp) and body["good"] == good
    planned = sum(p["qty"] for p in world["sent"] if p["seq"] == len(CFG.processes)
                  and t0 < CFG.minutes_of(__import__("datetime").datetime.fromisoformat(p["planned_end"])) <= end)
    assert body["planned"] == planned
    assert body["achievement"] == pytest.approx(good / planned)
    orders = world["client"].get("/api/orders", params={"limit": 2000}).json()
    win = [o for o in orders if o["shipped_ts"]
           and t0 < CFG.minutes_of(__import__("datetime").datetime.fromisoformat(o["shipped_ts"])) <= end]
    assert body["shipped"] == len(win) and body["on_time"] == sum(not o["late"] for o in win)
    assert len(body["machines"]) == len(CFG.machines)
    assert body["bottleneck"] in {m.id for m in CFG.machines} | {None}


def test_unit_cost_matches_direct_count(world):
    sink, end = world["sink"], world["end_min"]
    t0 = end - 7 * 1440
    hourly = CFG.raw["cost"]["machine_hourly"]
    proc = {m.id: m.process for m in CFG.machines}
    insp = defaultdict(list)
    for e in sink.events:
        if e.type == "part_done" and "pass" in e.data:
            insp[e.data["lot_id"]].append(e)
    lot_qty = {p["lot_id"]: (p["qty"], p["product"]) for p in world["sent"]}
    done = {lot for lot, es in insp.items() if len(es) >= lot_qty[lot][0] and t0 < max(e.t for e in es) <= end}
    # 상태 구간(설비별): SETUP 시간을 그 작업지시의 LOT에
    setup = Counter()
    by_m = defaultdict(list)
    for e in sink.events:
        if e.type == "state":
            by_m[e.machine].append(e)
    for m, es in by_m.items():
        for a, b in zip(es, es[1:]):
            if a.data["state"] == "SETUP" and a.data.get("wo_id"):
                lot = a.data["wo_id"].rsplit("-", 1)[0]
                if lot in done:
                    setup[lot] += (b.t - a.t) / 60 * hourly[proc[m]]
    agg = defaultdict(lambda: [0, 0, 0.0])           # 투입, 양품, 비용
    for e in sink.events:
        if e.type == "part_done" and e.data["lot_id"] in done:
            agg[lot_qty[e.data["lot_id"]][1]][2] += e.data["cycle_min"] / 60 * hourly[proc[e.machine]]
    for lot in done:
        qty, prod = lot_qty[lot]
        mat = CFG.products[prod]["material"]
        agg[prod][0] += qty
        agg[prod][1] += sum(e.data["pass"] for e in insp[lot])
        agg[prod][2] += qty * CFG.raw["materials"][mat]["unit_cost"] + setup[lot]
    body = {c["product"]: c for c in world["client"].get("/api/costs", params={"days": 7}).json()}
    assert set(body) == set(agg)
    for prod, (started, good, total) in agg.items():
        c = body[prod]
        assert c["started"] == started and c["good"] == good
        assert c["unit_cost"] == pytest.approx(total / good, abs=0.1)
        assert c["material"] + c["processing"] + c["defect_loss"] == pytest.approx(c["unit_cost"], abs=0.3)


def test_schedule_gantt_and_reschedule_request(world):
    """5일차: 간트 차트(계획·실제), 재스케줄 기록, 다시 계획 요청."""
    g = world["client"].get("/api/schedule", params={"hours_back": 72}).json()
    assert g["method"] == CFG.raw["scheduling"]["method"]
    assert g["bars"] and len(g["runs"]) == 2 and g["runs"][0]["run_id"] > g["runs"][1]["run_id"]
    assert {b["status"] for b in g["bars"]} <= {"done", "running", "queued", "held"}
    for b in g["bars"]:
        assert (b["status"] == "done") == (b["actual_end"] is not None)
        assert b["planned_end"] >= b["planned_start"]
    assert world["client"].post("/api/schedule/run").status_code == 202


def _lot_stage_from_sim(sink, end_min):
    """시뮬레이터 이벤트로 LOT마다 마지막으로 끝낸 공정 순번과 지금 가공 중인 공정 순번."""
    done, started = defaultdict(int), {}
    for e in sink.events:
        if e.t > end_min or not e.data.get("lot_id"):
            continue
        if e.type == "wo_start":
            started[e.data["lot_id"]] = e.data["seq"]
        elif e.type == "wo_done":
            done[e.data["lot_id"]] = max(done[e.data["lot_id"]], e.data["seq"])
    return done, started


def test_flow_overview_matches_simulator(world):
    """5-2: 흐름 화면의 단계별 LOT 수가 시뮬레이터 이벤트로 센 값과 같고, 막힘·지연 위험 규칙을 지킨다."""
    c = world["client"]
    ov = c.get("/api/flow").json()
    done, started = _lot_stage_from_sim(world["sink"], world["end_min"])
    procs = CFG.processes
    open_lots = world["repo"]._all(
        "SELECT l.lot_id, l.issued_ts FROM product_lot l JOIN customer_order o USING (order_id) WHERE o.shipped_ts IS NULL")
    want = Counter()
    for r in open_lots:
        n = done.get(r["lot_id"], 0)
        if r["issued_ts"] is None:
            want["material"] += 1
        elif n == len(procs):
            want["ship"] += 1
        else:
            proc = procs[n]
            want[proc, "run" if started.get(r["lot_id"]) == n + 1 else "wait"] += 1
    stages = {s["key"]: s for s in ov["stages"]}
    assert stages["material"]["count"] == want["material"] and stages["ship"]["count"] == want["ship"]
    for p in procs:
        assert (stages[p]["run"], stages[p]["wait"]) == (want[p, "run"], want[p, "wait"]), p
    assert ov["summary"]["lots"] == len(open_lots)
    assert sum(s["count"] for s in ov["stages"] if s["unit"] == "LOT") == len(open_lots)
    assert sum(s.get("bottleneck", False) for s in ov["stages"]) == 1
    hours = ov["blocked_wait_hours"]
    for a in ov["attention"]:
        if a["kind"] == "blocked":
            assert a["wait_hours"] > hours and not a["running"]
        else:
            assert a["late_hours"] > 0
    due = {r["order_id"]: r["due_ts"] for r in world["repo"]._all("SELECT order_id, due_ts FROM customer_order")}
    fcs = MesService(CFG, world["repo"], Collect()).order_forecasts(world["end"])
    risky = {oid for oid, f in fcs.items() if f.end and f.end > due[oid]}
    assert {a["order_id"] for a in ov["attention"] if a["kind"] == "risk"} == risky
    assert ov["summary"]["avg_lead_hours"] and 0 <= ov["summary"]["wait_pct"] <= 100
    assert {a["kind"] for a in ov["attention"]} <= {"blocked", "risk"}
    assert ov["summary"]["blocked"] == sum(s.get("blocked", 0) for s in ov["stages"])


def test_flow_stage_and_order_detail(world):
    """5-2: 공정 상세는 스케줄 순서로 기다리는 LOT을 보이고, 주문 상세의 실제 시작·끝이 시뮬레이터와 같다."""
    c = world["client"]
    times = {}
    for e in world["sink"].events:
        if e.type in ("wo_start", "wo_done") and e.t <= world["end_min"]:
            times.setdefault((e.data["wo_id"], e.type), CFG.factory_time(e.t))
    for p in CFG.processes:
        st = c.get(f"/api/flow/stage/{p}").json()
        starts = [w["planned_start"] for w in st["waiting"]]
        assert starts == sorted(starts)
        for w in st["waiting"]:
            assert w["blocked"] == (w["wait_hours"] > st["blocked_wait_hours"])
        assert all(d["done"] >= d["start"] for d in st["done_today"])
    assert c.get("/api/flow/stage/없음").status_code == 404
    assert c.get("/api/flow/orders/없음").status_code == 404
    oid = world["repo"]._one("SELECT order_id FROM product_lot ORDER BY created_ts DESC LIMIT 1 OFFSET 3")["order_id"]
    od = c.get(f"/api/flow/orders/{oid}").json()
    assert od["order"]["order_id"] == oid and od["lots"]
    for lot in od["lots"]:
        for s in lot["steps"]:
            wo = f"{lot['lot_id']}-{s['seq']}"
            for key, ev in (("start", "wo_start"), ("done", "wo_done")):
                got = datetime.fromisoformat(s[key]) if s[key] else None
                assert got == times.get((wo, ev)), (wo, key)
            if s["done"] is None:
                assert s["forecast_end"] is not None
