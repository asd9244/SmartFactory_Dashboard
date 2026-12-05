from datetime import datetime, timedelta

import pytest

from backend.mes import LotPlan, MachineLoad, Planner, lots_for_order, split_qty, temp_orders_for_day
from simulator import config

CFG = config.load()
T0 = CFG.start_time   # 2026-12-01 08:00


@pytest.mark.parametrize("qty,expected", [(60, [30, 30]), (50, [50]), (40, [40]), (101, [34, 34, 33]), (1, [1])])
def test_split_qty(qty, expected):
    assert split_qty(qty, 50) == expected
    assert sum(split_qty(qty, 50)) == qty


def test_temp_orders_for_day():
    release, orders = temp_orders_for_day(CFG, 1)
    assert release == datetime.fromisoformat("2026-12-02T08:00:00+09:00")
    assert [(o.order_id, o.product, o.qty) for o in orders] == [
        ("T20261202-01", "A", 60), ("T20261202-02", "B", 50), ("T20261202-03", "C", 40)]
    assert all(o.due_ts == release + timedelta(days=3) for o in orders)


def test_lots_for_order():
    _, orders = temp_orders_for_day(CFG, 0)
    lots = lots_for_order(CFG, orders[0])
    assert [(lt.lot_id, lt.qty) for lt in lots] == [("T20261201-01-L1", 30), ("T20261201-01-L2", 30)]
    assert lots[0].material_lot == "RB-20261201-01"


def lot(lot_id, product, qty):
    return LotPlan(lot_id, "O", product, qty, "RB", T0)


def test_plan_follows_process_order_and_waits_for_previous_step():
    wos = Planner(CFG).plan_lot(lot("L1", "A", 30), T0, {})
    assert [w.process for w in wos] == ["선반", "밀링", "연마", "검사"]
    assert [w.wo_id for w in wos] == ["L1-1", "L1-2", "L1-3", "L1-4"]
    for prev, nxt in zip(wos, wos[1:]):
        assert nxt.planned_start >= prev.planned_end
    # 08:00은 인수인계라 08:30부터. 셋업 평균 22.5분 + 4분 x 30개 = 142.5분
    assert wos[0].planned_start == T0 + timedelta(minutes=30)
    assert wos[0].planned_end == T0 + timedelta(minutes=30 + 22.5 + 120)


def test_plan_picks_machine_that_is_free_first():
    loads = {"L-01": MachineLoad(free_at=500, product="A")}
    wos = Planner(CFG).plan_lot(lot("L1", "A", 10), T0, loads)
    assert wos[0].machine_id == "L-02"                     # L-01은 500분까지 바쁨
    assert loads["L-02"].free_at == CFG.minutes_of(wos[0].planned_end)


def test_two_lots_spread_over_two_lathes():
    p, loads = Planner(CFG), {}
    a = p.plan_lot(lot("L1", "A", 30), T0, loads)
    b = p.plan_lot(lot("L2", "B", 30), T0, loads)
    assert {a[0].machine_id, b[0].machine_id} == {"L-01", "L-02"}
    assert {a[1].machine_id, b[1].machine_id} == {"M-01", "M-02"}
    assert a[2].machine_id == b[2].machine_id == "G-01"    # 연마는 1대뿐이라 줄을 선다
    assert b[2].planned_start >= a[2].planned_end or a[2].planned_start >= b[2].planned_end


def test_no_setup_estimate_for_same_product():
    loads = {m: MachineLoad(0, "A") for m in ("L-01", "L-02")}
    wos = Planner(CFG).plan_lot(lot("L1", "A", 10), T0, loads)
    assert wos[0].planned_end - wos[0].planned_start == timedelta(minutes=40)


def test_plan_skips_handover():
    # 19:50 시작, 선반 A 10개 + 셋업 없음 = 40분 -> 20:00~20:30 인수인계를 건너뛰어 21:00 끝
    loads = {m: MachineLoad(0, "A") for m in ("L-01", "L-02")}
    now = T0 + timedelta(hours=11, minutes=50)
    wos = Planner(CFG).plan_lot(lot("L1", "A", 10), now, loads)
    assert wos[0].planned_end == T0 + timedelta(hours=13)


def test_payload_matches_simulator_work_order():
    from simulator.mqtt_io import parse_workorder
    import json
    wo = Planner(CFG).plan_lot(lot("L1", "C", 5), T0, {})[1]
    parsed = parse_workorder(json.dumps(wo.payload("RB-1")).encode())
    assert (parsed.wo_id, parsed.seq, parsed.process, parsed.machine, parsed.qty, parsed.material_lot) == \
           ("L1-2", 2, "밀링", wo.machine_id, 5, "RB-1")
