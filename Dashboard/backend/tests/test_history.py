"""과거 데이터 생성(history.py)과 메모리 저장소(memrepo.py).

- 같은 시드 -> 같은 결과(재현성)
- MemRepo로 돌린 MES가 PgRepo(실제 DB)로 돌린 MES와 똑같이 판단하는지: TEST_DATABASE_URL이 있을 때만
"""
from __future__ import annotations

import json

import pytest

from backend.history import simulate
from conftest import ADMIN_URL, fresh_db
from simulator import config
from simulator.core import Factory, FaultCommand, ListSink, WorkOrder

CFG = config.load()
DAYS = 8
TICK = 10
SCHEDULE = {3 * 1440: ("M-01", "bearing"), 4 * 1440 + 240: ("G-01", "breakdown"), 5 * 1440: ("M-02", "maintain_bearing")}


class Scheduled:
    """정해진 공장 시각에 명령을 낸다(시험용 보전 정책)."""

    def __init__(self, schedule):
        self.schedule = dict(schedule)

    def on_tick(self, t, factory, send):
        if t in self.schedule:
            send(*self.schedule.pop(t))


def _log(run):
    return [(t, c.wo_id if isinstance(c, WorkOrder) else (c.cmd_id, c.kind)) for t, c in run.commander.log]


def test_same_seed_same_history():
    a = simulate(CFG, 5, policy=Scheduled(SCHEDULE), tick_min=TICK)
    b = simulate(CFG, 5, policy=Scheduled(SCHEDULE), tick_min=TICK)
    assert _log(a) == _log(b) and len(a.commander.log) > 60   # 5일 동안 보낸 작업지시·명령(5일차부터 하나씩 보냄)
    assert a.repo.table_rows() == b.repo.table_rows()


def test_history_runs_the_whole_order_flow():
    sink = ListSink()
    run = simulate(CFG, DAYS, sinks=[sink], policy=Scheduled(SCHEDULE), tick_min=TICK)
    rows = run.repo.table_rows()
    shipped = [r for r in rows["customer_order"] if r[8] is not None]
    assert len(shipped) >= len(rows["customer_order"]) - 8      # 마지막 2~3일 주문만 남는다
    done = {e.data["wo_id"] for e in sink.events if e.type == "wo_done"}
    assert all(r[10] is not None for r in rows["work_order"] if r[0] in done)   # 끝난 작업지시는 모두 하달됐던 것
    # 결정 0033: 과거 데이터는 공장에 바로 넣었으니 하달한 것은 모두 받은 것(DB에 옮겨도 실시간 MES가 다시 보내지 않는다)
    assert all(r[11] == r[10] for r in rows["work_order"] if r[10] is not None)
    assert len(rows["schedule_run"]) > DAYS                     # 새 LOT·고장마다 다시 계획
    assert len(rows["purchase_order"]) > 2                      # 처음 재고 + 재주문 발주
    kinds = [(e.machine, e.type) for e in sink.events if e.type in ("breakdown", "maintenance")]
    assert ("M-02", "maintenance") in kinds and ("G-01", "breakdown") in kinds
    # 넣은 작업지시는 모두 공장이 받았다: 이벤트에 나온 작업지시 = 하달한 작업지시
    started = {e.data["wo_id"] for e in sink.events if e.type == "wo_start"}
    assert started <= {r[0] for r in rows["work_order"]}


@pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 시험 건너뜀")
def test_memrepo_decides_like_pgrepo():
    """같은 공장을 PgRepo(이벤트를 DB에 넣고 SQL로 셈)로 돌려, MemRepo와 하달·표 내용이 같은지 본다."""
    import psycopg

    from backend.repo import PgRepo
    from backend.service import MesService

    mem = simulate(CFG, DAYS, policy=Scheduled(SCHEDULE), tick_min=TICK)

    class Direct:
        def __init__(self, f):
            self.f, self.log = f, []

        def send_work_order(self, machine_id, p):
            wo = WorkOrder(p["wo_id"], p["lot_id"], p["seq"], p["process"], p["machine"], p["product"], p["qty"],
                           p.get("material_lot", ""))
            if self.f.submit(wo):
                self.log.append((self.f.now, wo))

    with fresh_db("factory_test_memrepo") as url:
        repo = PgRepo(url, last_seq=len(CFG.processes))
        sink = ListSink()
        f = Factory(CFG, sink)
        cmd = Direct(f)
        svc = MesService(CFG, repo, cmd)
        sched, n, done = dict(SCHEDULE), 0, 0
        with psycopg.connect(url, autocommit=True) as conn:
            t = 0
            while t < DAYS * 1440:
                t += TICK
                f.run_until(t)
                new = sink.events[done:]
                conn.cursor().executemany(
                    "INSERT INTO machine_event (ts, machine_id, event_type, event_id, wo_id, lot_id, data) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    [(CFG.factory_time(e.t), e.machine, e.type, f"t-{done + i}", e.data.get("wo_id"),
                      e.data.get("lot_id"), json.dumps(e.data, ensure_ascii=False)) for i, e in enumerate(new)])
                done = len(sink.events)
                svc.tick(CFG.factory_time(t))
                if t in sched:
                    n += 1
                    machine, kind = sched.pop(t)
                    f.inject(FaultCommand(f"hist-{n}", machine, kind))
                    cmd.log.append((t, FaultCommand(f"hist-{n}", machine, kind)))
            pg_log = [(t, c.wo_id if isinstance(c, WorkOrder) else (c.cmd_id, c.kind)) for t, c in cmd.log]
            assert pg_log == _log(mem)
            mem_rows = mem.repo.table_rows()
            for table, key in (("customer_order", "order_id"), ("purchase_order", "po_id"),
                               ("product_lot", "lot_id"), ("work_order", "wo_id")):
                pg = conn.execute(f"SELECT * FROM {table} ORDER BY {key}").fetchall()
                assert sorted(mem_rows[table]) == sorted(tuple(r) for r in pg), table
        repo.close()
