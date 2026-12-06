"""납기 예측: 설비 대기열을 다시 줄 세워 끝나는 시각과 기다리는 이유를 구한다."""
import pytest

from backend.predict import MachineNow, OpenWo, forecast
from simulator import config
from simulator.core import ShiftCalendar

CFG = config.load()
CAL = ShiftCalendar(CFG)
PROC = {m.id: m.process for m in CFG.machines}
REPAIR = {"bearing": 360.0, "random": 120.0, "cooling": 60.0}
SETUP = 22.5


def wo(lot, seq, machine, qty=10, product="A", produced=0, started=False, ready=None):
    return OpenWo(f"{lot}-{seq}", lot, seq, machine, product, qty, produced, started, ready)


def idle(*ids, product="A"):
    return [MachineNow(i, "IDLE", 0, None, product) for i in ids]


def run(now, machines, wos):
    return forecast(now, machines, wos, CAL, CFG.std_time, PROC, SETUP, REPAIR)


def test_lot_flows_through_steps_in_order():
    # 08:00(0분)부터 A 10개: 선반 40분 -> 밀링 60분 -> 연마 50분 -> 검사 10분. 셋업 없음(같은 제품)
    wos = [wo("L", 1, "L-01", ready=60), wo("L", 2, "M-01"), wo("L", 3, "G-01"), wo("L", 4, "Q-01")]
    fc = run(60, idle("L-01", "M-01", "G-01", "Q-01"), wos)
    assert [fc.wo[f"L-{s}"].end for s in (1, 2, 3, 4)] == [100, 160, 210, 220]
    assert all(fc.wo[f"L-{s}"].wait is None for s in (1, 2, 3, 4))


def test_started_work_counts_only_remaining_pieces():
    fc = run(60, idle("L-01"), [wo("L", 1, "L-01", produced=7, started=True)])
    assert fc.wo["L-1"].end == 60 + 3 * 4


def test_setup_added_when_product_changes():
    fc = run(60, idle("L-01", product="B"), [wo("L", 1, "L-01", ready=60)])
    assert fc.wo["L-1"].end == 60 + SETUP + 40


def test_breakdown_delays_by_mean_repair_and_is_the_reason():
    machines = [MachineNow("M-01", "BREAKDOWN", 50, "bearing", "A")]
    fc = run(60, machines, [wo("L", 2, "M-01", ready=60)])
    assert fc.repair_until["M-01"] == 50 + 360
    assert fc.wo["L-2"].start == 410 and fc.wo["L-2"].end == 470
    w = fc.wo["L-2"].wait
    assert w.kind == "breakdown" and w.where == "M-01" and w.minutes == pytest.approx(350)
    assert fc.machine_free["M-01"] == 470


def test_breakdown_wait_counts_only_time_since_the_breakdown():
    # Y는 고장(50분) 전부터 대기열에 있었다(준비 0분). 수리(50~410분)와 겹치는 360분만 고장 대기로 센다.
    machines = [MachineNow("M-01", "BREAKDOWN", 50, "bearing", "A")]
    wos = [wo("X", 2, "M-01", started=True), wo("Y", 2, "M-01", ready=0)]
    fc = run(60, machines, wos)
    assert fc.wo["Y-2"].start == 470
    w = fc.wo["Y-2"].wait
    assert w.kind == "breakdown" and w.minutes == pytest.approx(360)


def test_first_ready_goes_first_like_the_simulator():
    # 대기열 첫 번째(X)는 앞 공정이 늦게 끝나고, 두 번째(Y)는 지금 준비됨 -> Y를 먼저 한다
    wos = [wo("X", 1, "L-01", qty=50, ready=60),       # 선반 200분 -> 260분에 밀링 준비
           wo("X", 2, "M-01", qty=50), wo("Y", 2, "M-01", qty=10, ready=60)]
    fc = run(60, idle("L-01", "M-01"), wos)
    assert fc.wo["Y-2"].start == 60 and fc.wo["Y-2"].end == 120
    assert fc.wo["X-2"].start == 260


def test_queue_wait_is_reported():
    wos = [wo("X", 1, "L-01", qty=50, ready=60), wo("Y", 1, "L-01", qty=10, ready=60)]
    fc = run(60, idle("L-01"), wos)
    assert fc.wo["Y-1"].start == 260
    assert fc.wo["Y-1"].wait.kind == "queue" and fc.wo["Y-1"].wait.minutes == pytest.approx(200)


def test_handover_is_skipped():
    # 19:50(710분)에 시작한 40분 작업: 20:00~20:30 인수인계를 건너뛰어 21:00(780분)에 끝난다
    fc = run(710, idle("L-01"), [wo("L", 1, "L-01", ready=710)])
    assert fc.wo["L-1"].end == 780


def test_remaining_work_counts_machining_setup_and_repair_not_waiting():
    machines = [MachineNow("M-01", "BREAKDOWN", 50, "bearing", "A"), *idle("L-01", "Q-01")]
    wos = [wo("L", 1, "L-01", qty=50, ready=60), wo("L", 2, "M-01", qty=50), wo("L", 4, "Q-01", qty=50, ready=None)]
    fc = run(60, machines, wos)
    assert fc.machine_work["L-01"] == 200                    # 선반 50 x 4분
    assert fc.machine_work["M-01"] == (410 - 60) + 300       # 남은 수리 350분 + 밀링 50 x 6분
    assert fc.machine_work["Q-01"] == 0                      # 앞 공정(연마) 작업지시가 없어 계산 안 됨


def test_planned_maintenance_blocks_machine_until_done():
    """계획 보전 중인 설비는 보전 시간(maint_<대상>)이 끝나야 비고, 기다린 이유는 계획 보전 대기."""
    rep = REPAIR | {"maint_bearing": 120.0}
    ms = [MachineNow("M-01", "MAINT", 60, "bearing", "A")]
    fc = forecast(90, ms, [wo("L", 2, "M-01", ready=90)], CAL, CFG.std_time, PROC, SETUP, rep)
    assert fc.repair_until["M-01"] == 180
    assert fc.wo["L-2"].start == 180
    assert fc.wo["L-2"].wait.kind == "maintenance" and fc.wo["L-2"].wait.minutes == 90
