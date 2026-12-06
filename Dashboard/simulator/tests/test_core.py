from dataclasses import replace
from datetime import datetime

import pytest

from simulator import config
from simulator.core import (HANDOVER, IDLE, RUN, SETUP, Factory, ListSink, ShiftCalendar, WorkOrder)

CFG = config.load()
DAY = 1440
ROUTE = {"선반": "L-01", "밀링": "M-01", "연마": "G-01", "검사": "Q-01"}


def route(lot: str, product: str, qty: int, machines: dict | None = None) -> list[WorkOrder]:
    """LOT 하나의 작업지시 4개(선반 -> 밀링 -> 연마 -> 검사)."""
    m = {**ROUTE, **(machines or {})}
    return [WorkOrder(f"{lot}-{i + 1}", lot, i + 1, proc, m[proc], product, qty)
            for i, proc in enumerate(CFG.processes)]


def run(minutes: float, wos: list[WorkOrder], seed: int | None = None, cfg=CFG) -> ListSink:
    sink = ListSink()
    f = Factory(cfg, sink, seed=seed)
    for wo in wos:
        f.submit(wo)
    f.run_until(minutes)
    return sink


def events(sink, type_, machine=None):
    return [e for e in sink.events if e.type == type_ and (machine is None or e.machine == machine)]


def state_intervals(sink, machine, until):
    """(시작, 끝, 상태) 목록."""
    ch = [(e.t, e.data["state"]) for e in sink.events if e.type == "state" and e.machine == machine]
    return [(t, (ch[i + 1][0] if i + 1 < len(ch) else until), s) for i, (t, s) in enumerate(ch)]


DAILY = route("L1", "A", 30) + route("L2", "B", 50) + route("L3", "C", 40)


def test_same_seed_same_result():
    a, b = run(2 * DAY, DAILY), run(2 * DAY, DAILY)
    assert a.sensors == b.sensors and a.events == b.events and a.truths == b.truths
    assert len(a.sensors) > 0


def test_different_seed_different_result():
    assert run(DAY, DAILY, seed=1).events != run(DAY, DAILY, seed=2).events


def test_no_work_without_work_orders():
    sink = run(DAY, [])
    assert sink.sensors == []
    assert not events(sink, "part_done")


def test_handover_is_exactly_60_minutes_a_day_and_nothing_runs_then():
    # 일감이 넘치는 선반 하루: 인수인계 정지는 정확히 60분, 그동안 가공·셋업 없음
    sink = run(DAY, [WorkOrder("W", "L", 1, "선반", "L-01", "A", 10_000)])
    iv = state_intervals(sink, "L-01", DAY)
    assert sum(b - a for a, b, s in iv if s == HANDOVER) == pytest.approx(60)
    for a, b, s in iv:
        if s in (RUN, SETUP):
            assert not (a < 30 and b > 0) and not (a < 750 and b > 720), (a, b, s)
    assert not [r for r in sink.sensors if 0 < r.t <= 30 or 720 < r.t <= 750]


def test_next_process_waits_for_whole_lot():
    sink = run(2 * DAY, route("L1", "A", 30))
    done = {e.data["seq"]: e.t for e in events(sink, "wo_done")}
    start = {e.data["seq"]: e.t for e in events(sink, "wo_start")}
    assert sorted(done) == [1, 2, 3, 4]
    for seq in (2, 3, 4):
        assert start[seq] >= done[seq - 1]


def test_setup_only_when_product_changes():
    wos = route("L1", "A", 10) + route("L2", "A", 10) + route("L3", "B", 10)
    sink = run(2 * DAY, wos)
    setups = [e for e in events(sink, "state", "L-01") if e.data["state"] == SETUP]
    assert [e.data["wo_id"] for e in setups] == ["L1-1", "L3-1"]   # 처음, 그리고 A -> B로 바뀔 때만


def test_first_ready_work_order_goes_first():
    # M-01 대기열: L1(앞 공정 덜 끝남), L2(밀링부터 시작하는 가상 LOT라 바로 가능) -> L2가 먼저
    wos = [WorkOrder("L1-1", "L1", 1, "선반", "L-01", "A", 20),
           WorkOrder("L1-2", "L1", 2, "밀링", "M-01", "A", 20),
           WorkOrder("L2-2", "L2", 1, "밀링", "M-01", "A", 5)]
    sink = run(DAY, wos)
    assert [e.data["wo_id"] for e in events(sink, "wo_start", "M-01")] == ["L2-2", "L1-2"]


def test_duplicate_work_order_ignored():
    f = Factory(CFG, ListSink())
    wo = route("L1", "A", 5)[0]
    assert f.submit(wo) is True
    assert f.submit(wo) is False
    assert len(f.machines["L-01"].queue) == 1


def test_tool_change_every_200_wear():
    # 샤프트 A 마모 1/개 -> 1000개면 200개마다 교체해서 4번(마지막 200개 뒤에는 다음 제품이 없음)
    sink = run(10 * DAY, [WorkOrder("W", "L", 1, "선반", "L-01", "A", 1000)])
    changes = events(sink, "tool_change", "L-01")
    assert len(changes) == 4
    assert all(e.data["wear"] == 200 for e in changes)


def test_defects_found_only_at_inspection():
    sink = run(5 * DAY, DAILY)
    defects = {(t.data["lot_id"], t.data["piece"]) for t in sink.truths if t.kind == "defect"}
    inspected = events(sink, "part_done", "Q-01")
    failed = {(e.data["lot_id"], e.data["piece"]) for e in inspected if not e.data["pass"]}
    assert len(inspected) == 120
    assert failed == defects                      # 숨은 불량 = 검사 불합격, 정확히 같다
    tol = CFG.raw["inspection"]["tolerance_mm"]
    for e in inspected:
        nominal = CFG.products[e.data["product"]]["diameter_mm"]
        assert (abs(e.data["diameter"] - nominal) <= tol) == e.data["pass"]
    # 앞 공정 가공 완료 이벤트에는 합격 여부가 없다(그때는 모른다)
    assert all("pass" not in e.data for e in events(sink, "part_done", "L-01"))


def test_minor_stops_about_4_per_run_day():
    sink = run(20 * DAY, [WorkOrder("W", "L", 1, "선반", "L-01", "A", 100_000)])
    iv = state_intervals(sink, "L-01", 20 * DAY)
    run_days = sum(b - a for a, b, s in iv if s == RUN) / 1380
    stops = [(a, b) for a, b, s in iv if s == "MINOR_STOP"]
    assert 3 <= len(stops) / run_days <= 5
    assert all(2 - 1e-6 <= b - a <= 5 + 1e-6 for a, b in stops if not (a < 720 < b))


def test_tool_wear_raises_vibration():
    sink = run(3 * DAY, [WorkOrder("W", "L", 1, "선반", "L-01", "A", 600)])
    vib = [r for r in sink.sensors if r.machine == "L-01" and r.metric == "vibration_rms"]
    changes = [e.t for e in events(sink, "tool_change", "L-01")]
    first = changes[0]
    before = [r.value for r in vib if first - 120 < r.t < first]   # 교체 직전(마모 큼)
    after = [r.value for r in vib if first + 15 < r.t < first + 135]  # 교체 직후(마모 작음)
    assert sum(before) / len(before) > sum(after) / len(after) + 0.3


def test_product_c_draws_more_current():
    wos = [WorkOrder("A1", "LA", 1, "선반", "L-01", "A", 50), WorkOrder("C1", "LC", 1, "선반", "L-02", "C", 50)]
    sink = run(DAY, wos)
    cur = lambda m: [r.value for r in sink.sensors if r.machine == m and r.metric == "spindle_current"]
    assert sum(cur("L-02")) / len(cur("L-02")) > sum(cur("L-01")) / len(cur("L-01")) + 2


def test_idle_while_waiting_for_previous_process():
    sink = run(DAY, route("L1", "C", 40))
    first_state = [e.data["state"] for e in events(sink, "state", "G-01") if e.t >= 30][0]
    assert first_state == IDLE      # 연마는 앞 공정을 기다리며 대기


def test_shift_calendar():
    cal = ShiftCalendar(CFG)
    assert cal.shift_end(0) is None and cal.stop_reason(0) == HANDOVER
    assert cal.next_start(0) == 30
    assert cal.shift_end(30) == 720 and cal.shift_end(750) == DAY
    assert cal.add_work(0, 10) == 40              # 인수인계 30분을 건너뛴다
    assert cal.add_work(700, 30) == 760           # 20분 일하고 인수인계 30분 뒤 10분
    assert cal.add_work(30, 1380) == DAY          # 하루 근무 = 1380분


def test_factory_time():
    # 시뮬레이션 0분 = 과거 데이터 시작 = 실시간 시작(설정의 start_time) - history.days일
    live = datetime.fromisoformat(CFG.raw["start_time"])
    days = CFG.raw["history"]["days"]
    assert CFG.live_start == live
    assert CFG.factory_time(days * DAY + 60) == datetime.fromisoformat("2026-12-01T09:00:00+09:00")
    assert CFG.minutes_of(datetime.fromisoformat("2026-12-02T08:00:00+09:00")) == (days + 1) * DAY
    assert config.parse({**CFG.raw, "history": {"days": 0}}).start_time == live


def test_state_event_names_new_work_order_even_without_setup():
    # 같은 제품 LOT 두 개를 이어서 하면 셋업 없이 RUN이 이어진다. 그래도 두 번째 작업지시로 상태를 다시 알린다
    wos = [WorkOrder("W1", "X1", 1, "선반", "L-01", "A", 5), WorkOrder("W2", "X2", 1, "선반", "L-01", "A", 5)]
    sink = run(3 * 60, wos)
    runs = [e.data.get("wo_id") for e in sink.events if e.type == "state" and e.machine == "L-01"
            and e.data["state"] == RUN]
    assert "W1" in runs and "W2" in runs
    assert not events(sink, "state", "L-01")[-1].data.get("wo_id")   # 끝나면 작업지시 없이 대기
