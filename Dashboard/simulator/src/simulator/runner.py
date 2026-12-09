"""시뮬레이터 핵심을 현실 시간에 맞춰 돌리는 구동부. 입출력은 콜백으로 받는다."""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

from .core import Factory, FaultCommand, WorkOrder

Command = WorkOrder | FaultCommand
log = logging.getLogger(__name__)


def apply(factory: Factory, item: Command) -> bool:
    return factory.inject(item) if isinstance(item, FaultCommand) else factory.submit(item)


class RealtimeRunner:
    """공장 시간 1분씩 진행하고, 배속(현실 1초 = 공장 speed분)에 맞춰 쉰다."""

    def __init__(self, factory: Factory, speed: float, options: list[float],
                 on_tick: Callable[[float, float], None] | None = None,
                 on_submit: Callable[[float, Command], None] | None = None,
                 on_pause: Callable[[float], None] | None = None, pause_heartbeat_s: float = 1.0,
                 hold: Callable[[], bool] | None = None) -> None:
        self.factory = factory
        self.hold = hold                    # True인 동안 멈춤처럼 쉰다(저널에 안 적는다). 예: 게이트웨이가 없을 때
        self.on_pause = on_pause            # 멈춰 있는 동안 pause_heartbeat_s(현실 초)마다 부른다(살아 있다는 신호)
        self.pause_heartbeat_s = pause_heartbeat_s
        self._paused = False
        self.on_submit = on_submit
        self.options = sorted(float(o) for o in options)
        self.on_tick = on_tick
        self._lock = threading.Lock()
        self._speed = self._check(speed)
        self._rebase = True
        self._inbox: queue.Queue[Command] = queue.Queue()
        self._calls: queue.Queue[Callable[[Factory], None]] = queue.Queue()

    def call(self, fn: Callable[[Factory], None]) -> None:
        """공장 스레드에서 fn(factory)를 부른다(다음 1분 경계, 멈춰 있어도). 상태 요약(디지털 트윈)에 쓴다."""
        self._calls.put(fn)

    def _run_calls(self) -> None:
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                return
            try:
                fn(self.factory)
            except Exception:   # 요청 하나가 실패해도 공장은 계속 돈다
                log.exception("공장 스레드 호출 실패")

    def submit(self, item: Command) -> None:
        """작업지시나 고장 명령. 다른 스레드(MQTT 수신)에서 불러도 된다. 다음 1분 경계에서 공장에 넣는다."""
        self._inbox.put(item)

    def _drain(self) -> None:
        while True:
            try:
                item = self._inbox.get_nowait()
            except queue.Empty:
                return
            apply(self.factory, item)
            if self.on_submit:
                self.on_submit(self.factory.now, item)

    def _check(self, s: float) -> float:
        s = float(s)
        if s not in self.options:
            raise ValueError(f"허용되지 않는 배속 {s:g} (가능: {', '.join(f'{o:g}' for o in self.options)})")
        return s

    @property
    def speed(self) -> float:
        return self._speed

    def set_speed(self, s: float) -> float:
        """허용 목록에 없는 배속이면 ValueError. 바꾸지 않는다."""
        s = self._check(s)
        with self._lock:
            self._speed = s
            self._rebase = True  # 기준점을 다시 잡아 배속 변경이 시각을 튀게 하지 않도록
        return self._speed

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, p: bool) -> bool:
        """공장 시간을 멈추거나 다시 흐르게 한다. 멈춘 동안 받은 명령은 다시 흐를 때 넣는다."""
        with self._lock:
            if self._paused != bool(p):
                self._paused = bool(p)
                self._rebase = True  # 다시 흐를 때 멈춘 시간만큼 따라잡으려 서두르지 않게
        return self._paused

    def step(self, speed: float | None = None) -> None:
        """공장 시간 1분: 받은 작업지시를 넣고, 1분 진행하고, on_tick을 부른다. 쉬지 않는다."""
        self._drain()
        self.factory.run_until(self.factory.now + 1)
        if self.on_tick:
            self.on_tick(self.factory.now, self._speed if speed is None else speed)

    def run(self, stop: threading.Event, max_ticks: int | None = None) -> int:
        ticks = 0
        ref_real = ref_sim = 0.0
        while not stop.is_set() and (max_ticks is None or ticks < max_ticks):
            held = self.hold() if self.hold else False
            with self._lock:
                paused = self._paused or held
                if paused:
                    self._rebase = True  # 다시 흐를 때 멈춘 시간만큼 따라잡으려 서두르지 않게
                elif self._rebase:
                    ref_real, ref_sim, self._rebase = time.monotonic(), self.factory.now, False
                speed = self._speed
            self._run_calls()
            if paused:
                if self.on_pause:
                    self.on_pause(self.factory.now)
                stop.wait(self.pause_heartbeat_s)
                continue
            self.step(speed)
            ticks += 1
            wait = ref_real + (self.factory.now - ref_sim) / speed - time.monotonic()
            if wait > 0:
                stop.wait(wait)
        return ticks
