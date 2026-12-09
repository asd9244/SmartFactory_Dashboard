import threading
import time

import pytest

from simulator import config
from simulator.core import Factory, ListSink
from simulator.runner import RealtimeRunner

CFG = config.load()


def test_runner_paces_by_speed():
    # 배속 60: 공장 30분 = 현실 약 0.5초
    runner = RealtimeRunner(Factory(CFG, ListSink()), 60, CFG.speed_options)
    t0 = time.monotonic()
    runner.run(threading.Event(), max_ticks=30)
    elapsed = time.monotonic() - t0
    assert 0.4 < elapsed < 0.8


@pytest.mark.parametrize("speed", [10, 20, 30, 60])
def test_allowed_speeds(speed):
    runner = RealtimeRunner(Factory(CFG, ListSink()), 10, CFG.speed_options)
    assert runner.set_speed(speed) == speed


@pytest.mark.parametrize("speed", [0, 1, 15, 61, 1000])
def test_other_speeds_rejected_and_unchanged(speed):
    runner = RealtimeRunner(Factory(CFG, ListSink()), 10, CFG.speed_options)
    with pytest.raises(ValueError):
        runner.set_speed(speed)
    assert runner.speed == 10


def test_speed_change_takes_effect():
    # 배속 10으로 공장 10분(약 1초) 진행 중 60으로 바꾸면 나머지는 빨라진다
    runner = RealtimeRunner(Factory(CFG, ListSink()), 10, CFG.speed_options)
    threading.Timer(0.3, runner.set_speed, args=(60,)).start()
    t0 = time.monotonic()
    runner.run(threading.Event(), max_ticks=30)
    elapsed = time.monotonic() - t0
    # 0.3초 동안 약 3분, 남은 27분은 0.45초 -> 약 0.75초 (바뀌지 않았다면 3초)
    assert elapsed < 1.2


def test_pause_stops_factory_time_and_resume_continues():
    # 멈추면 공장 시각이 그대로이고 살아 있다는 신호(on_pause)만 나간다. 다시 흐르면 이어서 간다
    beats = []
    runner = RealtimeRunner(Factory(CFG, ListSink()), 60, CFG.speed_options,
                            on_pause=beats.append, pause_heartbeat_s=0.05)
    stop = threading.Event()
    th = threading.Thread(target=runner.run, args=(stop,))
    th.start()
    time.sleep(0.2)
    assert runner.set_paused(True)
    time.sleep(0.1)                     # 진행 중이던 1분이 끝나기를 기다림
    t_paused = runner.factory.now
    time.sleep(0.4)
    assert runner.factory.now == t_paused and len(beats) >= 3 and set(beats) == {t_paused}
    assert not runner.set_paused(False)
    time.sleep(0.3)
    stop.set()
    th.join()
    # 다시 흐른 뒤 멈춘 시간을 따라잡으려 몰아서 가지 않는다: 0.3초 x 배속 60 = 약 18분
    assert 5 < runner.factory.now - t_paused < 30


def test_call_runs_in_factory_thread_even_when_paused():
    """상태 요약 요청(디지털 트윈)은 멈춰 있어도 공장 스레드에서 처리한다."""
    runner = RealtimeRunner(Factory(CFG, ListSink()), 60, CFG.speed_options, pause_heartbeat_s=0.01)
    runner.set_paused(True)
    got = []
    runner.call(lambda f: got.append((threading.current_thread().name, f.snapshot()["t"])))
    stop = threading.Event()
    th = threading.Thread(target=runner.run, args=(stop,), name="factory")
    th.start()
    time.sleep(0.1)
    stop.set()
    th.join()
    assert got == [("factory", 0)]


def test_hold_stops_time_like_pause_without_changing_pause_state():
    """게이트웨이가 없을 때(hold)는 멈춤처럼 공장 시각이 서지만, 사용자가 누른 멈춤 상태는 그대로다(결정 0032)."""
    gate = {"held": False}
    beats = []
    runner = RealtimeRunner(Factory(CFG, ListSink()), 60, CFG.speed_options,
                            on_pause=beats.append, pause_heartbeat_s=0.05, hold=lambda: gate["held"])
    stop = threading.Event()
    th = threading.Thread(target=runner.run, args=(stop,))
    th.start()
    time.sleep(0.2)
    gate["held"] = True
    time.sleep(0.1)
    t_held = runner.factory.now
    time.sleep(0.4)
    assert runner.factory.now == t_held and len(beats) >= 3 and not runner.paused
    gate["held"] = False
    time.sleep(0.3)
    stop.set()
    th.join()
    assert 5 < runner.factory.now - t_held < 30   # 멈춘 동안을 따라잡으려 몰아서 가지 않는다
