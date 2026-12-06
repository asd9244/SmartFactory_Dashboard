"""고장: 베어링 마모(밀링), 냉각 이상(연마), 돌발 고장(전 설비), 제어 화면에서 넣는 고장·조짐."""
import statistics as st

import pytest

from simulator import config
from simulator.core import BREAKDOWN, RUN, Factory, FaultCommand, ListSink, WorkOrder

CFG = config.load()
F = CFG.raw["faults"]
DAY = 1440


def busy(machine: str, process: str, n: int = 2000, product: str = "A") -> list[WorkOrder]:
    """설비 하나에 끊이지 않게 일을 준다(공정 1번째로 넣어 앞 공정을 기다리지 않게)."""
    return [WorkOrder(f"W{i}", f"LOT{i}", 1, process, machine, product, 50) for i in range(n)]


def run(days: float, wos, seed=None, inject=()):
    sink = ListSink()
    f = Factory(CFG, sink, seed=seed)
    for wo in wos:
        f.submit(wo)
    for t, cmd in inject:
        f.run_until(t)
        assert f.inject(cmd)
    f.run_until(days * DAY)
    return sink, f


def breakdowns(sink, machine, cause=None):
    return [e for e in sink.events if e.type == "breakdown" and e.machine == machine
            and (cause is None or e.data["cause"] == cause)]


def run_minutes_at(sink, machine, t):
    """t까지 누적 가공 시간(분). 상태 이벤트로 직접 센다."""
    ch = [(e.t, e.data["state"]) for e in sink.events if e.type == "state" and e.machine == machine]
    total = 0.0
    for i, (a, s) in enumerate(ch):
        b = ch[i + 1][0] if i + 1 < len(ch) else t
        if s == RUN and a < t:
            total += min(b, t) - a
    return total


@pytest.fixture(scope="module")
def mill():
    return run(60, busy("M-01", "밀링"))


def test_bearing_fails_when_its_life_is_used_up(mill):
    sink, _ = mill
    lives = [t.data["life_hours"] for t in sink.truths if t.kind == "bearing_installed" and t.data["machine"] == "M-01"]
    fails = breakdowns(sink, "M-01", "bearing")
    assert len(fails) >= 3
    # 베어링을 새로 단 뒤 가공 시간이 그 베어링 수명에 이르면 고장 난다
    installed_at = [0.0] + [e.t for e in sink.events if e.type == "repaired" and e.machine == "M-01"
                            and e.data["cause"] == "bearing"]
    for life, t0, fail in zip(lives, installed_at, fails):
        used = run_minutes_at(sink, "M-01", fail.t) - run_minutes_at(sink, "M-01", t0)
        assert used == pytest.approx(life * 60, rel=0.02)


def test_bearing_repair_takes_4_to_8_hours_and_nothing_runs(mill):
    sink, _ = mill
    lo, hi = F["bearing"]["repair_hours"]
    for e in sink.events:
        if e.type == "repaired" and e.machine == "M-01" and e.data["cause"] == "bearing":
            assert lo * 60 <= e.data["repair_min"] <= hi * 60
    down = [(e.t, e.t + t.data["repair_min"]) for e, t in zip(
        breakdowns(sink, "M-01"), [t for t in sink.truths if t.kind == "breakdown" and t.data["machine"] == "M-01"])]
    parts = [e.t for e in sink.events if e.type == "part_done" and e.machine == "M-01"]
    for a, b in down:
        assert not any(a < t < b for t in parts)


def test_vibration_rises_faster_near_bearing_failure(mill):
    sink, _ = mill
    fail = breakdowns(sink, "M-01", "bearing")[0].t
    vib = [(r.t, r.value) for r in sink.sensors if r.machine == "M-01" and r.metric == "vibration_rms" and r.t < fail]
    n = len(vib)
    first, mid, last = (st.mean(v for _, v in vib[a:b]) for a, b in ((0, n // 10), (n * 45 // 100, n * 55 // 100),
                                                                   (n * 9 // 10, n)))
    assert last - mid > 2 * (mid - first) > 0        # 끝으로 갈수록 빠르게
    assert last - first > 1.0                        # 고장 직전 약 2mm/s 증가(공구 마모분 제외해도 1 이상)


def test_cooling_anomaly_heats_coolant_raises_defects_then_stops():
    sink, _ = run(60, busy("G-01", "연마"))
    onsets = [t for t in sink.truths if t.kind == "cooling_onset" and t.data["machine"] == "G-01"]
    stops = breakdowns(sink, "G-01", "cooling")
    assert len(onsets) >= 2 and len(stops) >= 1
    on, stop = onsets[0].t, stops[0].t
    temp = [(r.t, r.value) for r in sink.sensors if r.machine == "G-01" and r.metric == "coolant_temp"]
    before = st.mean(v for t, v in temp if on - 600 <= t < on)
    near_stop = st.mean(v for t, v in temp if stop - 60 <= t < stop)
    assert near_stop - before > F["cooling"]["temp_rise"] * 0.7
    cooling_defects = [t for t in sink.truths if t.kind == "defect" and t.data["cause"] == "cooling"]
    assert cooling_defects and all(on < t.t <= stop or t.t > stops[0].t for t in cooling_defects)
    repaired = [e for e in sink.events if e.type == "repaired" and e.data["cause"] == "cooling"][0]
    assert repaired.data["repair_min"] == pytest.approx(60)


def test_random_breakdowns_are_rare_and_repaired_in_1_to_3_hours():
    sink, _ = run(120, busy("L-01", "선반", n=4000))
    fails = breakdowns(sink, "L-01", "random")
    run_h = run_minutes_at(sink, "L-01", 120 * DAY) / 60
    assert 1 <= len(fails) <= 3 * run_h / F["random"]["mtbf_hours"] + 2
    for e in sink.events:
        if e.type == "repaired" and e.data["cause"] == "random":
            assert 60 <= e.data["repair_min"] <= 180
    assert not breakdowns(sink, "L-01", "bearing") and not breakdowns(sink, "L-01", "cooling")


def test_injected_breakdown_stops_an_idle_machine_now():
    t = 2 * 60   # 일이 없는 L-02
    sink, f = run(1, [], inject=[(t, FaultCommand("c1", "L-02", "breakdown"))])
    states = [(e.t, e.data["state"]) for e in sink.events if e.type == "state" and e.machine == "L-02"]
    assert (t, BREAKDOWN) in states
    assert f.machines["L-02"].state != BREAKDOWN    # 3시간 안에 수리가 끝났다


def test_injected_breakdown_interrupts_machining():
    t = 3 * 60 + 0.5
    sink, _ = run(1, busy("L-01", "선반", n=10), inject=[(t, FaultCommand("c1", "L-01", "breakdown"))])
    b = breakdowns(sink, "L-01")
    assert b and b[0].t == t


def test_injected_bearing_wear_fails_within_8_machining_hours():
    t = 60
    sink, _ = run(3, busy("M-01", "밀링"), inject=[(t, FaultCommand("c1", "M-01", "bearing"))])
    fail = breakdowns(sink, "M-01", "bearing")[0]
    used = run_minutes_at(sink, "M-01", fail.t) - run_minutes_at(sink, "M-01", t)
    assert used == pytest.approx(F["inject"]["bearing_hours"] * 60, rel=0.02)


def test_injected_cooling_anomaly_stops_grinder_after_6_machining_hours():
    t = 60
    sink, _ = run(2, busy("G-01", "연마"), inject=[(t, FaultCommand("c1", "G-01", "cooling"))])
    fail = breakdowns(sink, "G-01", "cooling")[0]
    used = run_minutes_at(sink, "G-01", fail.t) - run_minutes_at(sink, "G-01", t)
    assert used == pytest.approx(F["inject"]["cooling_hours"] * 60, rel=0.02)


def test_inject_rejects_wrong_machine_and_duplicates():
    f = Factory(CFG, ListSink())
    assert not f.inject(FaultCommand("a", "L-01", "bearing"))     # 베어링 고장은 밀링만
    assert not f.inject(FaultCommand("b", "M-01", "cooling"))     # 냉각 이상은 연마만
    assert not f.inject(FaultCommand("c", "X-99", "breakdown"))
    assert f.inject(FaultCommand("d", "M-01", "bearing"))
    assert not f.inject(FaultCommand("d", "M-01", "bearing"))     # 같은 명령 두 번


def test_same_seed_same_faults():
    a, _ = run(20, busy("M-01", "밀링"), seed=5)
    b, _ = run(20, busy("M-01", "밀링"), seed=5)
    assert a.events == b.events and a.truths == b.truths


# ---- 계획 보전(4일차) ----
def test_maintain_bearing_resets_wear_without_breakdown():
    """베어링 교체 명령: 지금 깎는 제품 하나를 마친 뒤 2시간 MAINT, 새 베어링이 달리고 고장은 나지 않는다."""
    from simulator.core import MAINT
    wos = busy("M-01", "밀링", 200)
    sink, f = run(2, wos, inject=[(600, FaultCommand("m1", "M-01", "maintain_bearing"))])
    starts = [e for e in sink.events if e.machine == "M-01" and e.type == "maintenance"]
    done = [e for e in sink.events if e.machine == "M-01" and e.type == "maintained"]
    assert len(starts) == 1 and len(done) == 1
    assert done[0].t - starts[0].t == pytest.approx(F["maintenance"]["bearing"]["hours"] * 60)
    # 명령 뒤 처음 끝난 제품 바로 다음에 보전이 시작된다
    first_part = min(e.t for e in sink.events if e.machine == "M-01" and e.type == "part_done" and e.t >= 600)
    assert starts[0].t == pytest.approx(first_part)
    states = [e.data["state"] for e in sink.events if e.machine == "M-01" and e.type == "state"
              and starts[0].t <= e.t < done[0].t]
    assert states == [MAINT]
    installed = [t for t in sink.truths if t.kind == "bearing_installed" and t.data["machine"] == "M-01"]
    assert len(installed) == 2 and installed[1].t == pytest.approx(done[0].t)
    m = [t for t in sink.truths if t.kind == "maintenance"][0]
    assert m.data["kind"] == "bearing" and m.data["remaining_hours"] > 0


def test_maintain_rejected_on_wrong_machine_or_twice():
    sink = ListSink()
    f = Factory(CFG, sink)
    for wo in busy("M-01", "밀링", 5):
        f.submit(wo)
    f.run_until(120)
    assert not f.inject(FaultCommand("x1", "L-01", "maintain_bearing"))    # 선반엔 베어링 모델 없음
    assert not f.inject(FaultCommand("x2", "M-01", "maintain_cooling"))    # 밀링엔 냉각 모델 없음
    assert f.inject(FaultCommand("x3", "M-01", "maintain_bearing"))
    assert not f.inject(FaultCommand("x4", "M-01", "maintain_bearing"))    # 이미 받은 보전이 있음


def test_maintain_cooling_stops_active_anomaly():
    """냉각 이상 진행 중에 정비하면 정지(고장)로 가지 않는다."""
    wos = busy("G-01", "연마", 200)
    inj = [(300, FaultCommand("c1", "G-01", "cooling")), (420, FaultCommand("c2", "G-01", "maintain_cooling"))]
    sink, f = run(1, wos, inject=inj)
    assert not breakdowns(sink, "G-01", "cooling")
    assert any(e.type == "maintained" and e.machine == "G-01" for e in sink.events)
    assert f.machines["G-01"].cool_active is False


def test_maintenance_is_planned_stop_in_oee():
    from backend.oee import compute
    o = compute({"RUN": 600, "MAINT": 120, "IDLE": 0}, 600, 100, 100, 100)
    assert o.planned_min == 600 and o.availability == 1.0
