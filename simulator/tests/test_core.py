from dataclasses import replace
from datetime import datetime

from simulator import config
from simulator.core import HANDOVER, RUN, Factory, ListSink, ShiftCalendar

CFG = config.load()
DAY = 1440


def run(minutes: float, seed: int | None = None, cfg=CFG) -> ListSink:
    sink = ListSink()
    Factory(cfg, sink, seed=seed).run_until(minutes)
    return sink


def run_minutes(sink: ListSink, metric: str = "vibration_rms") -> list[float]:
    """센서 값이 나온 시각 = 가동 중이던 분."""
    return [r.t for r in sink.sensors if r.metric == metric]


def test_same_seed_same_result():
    a, b = run(2 * DAY), run(2 * DAY)
    assert a.sensors == b.sensors
    assert a.events == b.events
    assert len(a.sensors) > 0


def test_different_seed_different_result():
    assert run(600, seed=1).sensors != run(600, seed=2).sensors


def test_stopped_exactly_60_minutes_per_day():
    # 2교대 12시간, 인수인계 30분씩 -> 하루 가동 1380분, 정지 60분
    sink = run(3 * DAY + 1)
    for day in range(3):
        running = [t for t in run_minutes(sink) if day * DAY < t <= (day + 1) * DAY]
        assert len(running) == DAY - 60, f"{day + 1}일째 가동 {len(running)}분"


def test_no_sensor_data_during_handover():
    # 시작 08:00. 인수인계 08:00~08:30(0~30분), 20:00~20:30(720~750분)
    ts = run_minutes(run(DAY + 1))
    assert not [t for t in ts if 0 < t <= 30 or 720 < t <= 750]
    assert 31 in ts and 719 in ts and 751 in ts and DAY in ts  # 야간은 끊김 없이 다음날 08:00까지


def test_state_events_follow_handover():
    sink = run(DAY + 1)
    states = [(e.t, e.data["state"]) for e in sink.events if e.type == "state"]
    assert states == [(0, HANDOVER), (30, RUN), (720, HANDOVER), (750, RUN), (DAY, HANDOVER)]


def test_part_interrupted_by_handover_is_resumed():
    # 사이클 7분이면 근무 690분 = 7 x 98 + 4. 98번째 다음 제품은 4분 깎다 멈추고, 교대 뒤 3분 더 깎아 끝난다
    times = {**CFG.products["A"]["times"], "선반": 7}
    cfg = replace(CFG, products={**CFG.products, "A": {**CFG.products["A"], "times": times}})
    done = [e.t for e in run(DAY, cfg=cfg).events if e.type == "part_done"]
    assert done[97] == 30 + 98 * 7     # 716분: 교대 전 마지막 완성
    assert done[98] == 750 + 3         # 인수인계(720~750) 뒤 남은 3분
    # 버린 시간이 없으므로 하루 완성 수 = 가동 1380분 / 7
    assert len(done) == (DAY - 60) // 7


def test_part_count_matches_cycle_time():
    # 선반 샤프트 A 4분 -> 하루 가동 1380분에 345개
    parts = [e for e in run(DAY + 1).events if e.type == "part_done"]  # 345번째는 정확히 1440분에 끝난다
    assert len(parts) == (DAY - 60) // 4


def test_temperature_rises_while_running():
    temps = [r.value for r in run(300).sensors if r.metric == "spindle_temp"]
    assert temps[0] < 30 and temps[-1] > 42


def test_shift_calendar():
    cal = ShiftCalendar(CFG)
    assert cal.shift_end(0) is None          # 08:00 주간 인수인계
    assert cal.stop_reason(0) == HANDOVER
    assert cal.next_start(0) == 30           # 08:30 가동
    assert cal.shift_end(30) == 720          # 20:00까지
    assert cal.shift_end(750) == DAY         # 야간 20:30 ~ 다음날 08:00
    assert cal.next_start(720) == 750


def test_factory_time():
    assert CFG.factory_time(60) == datetime.fromisoformat("2026-12-01T09:00:00+09:00")
