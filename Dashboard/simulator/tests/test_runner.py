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
