"""공장 시뮬레이션 핵심.

입출력(MQTT, DB)을 모른다. 결과는 Sink에 넘기기만 한다.
같은 핵심을 실시간 모드, 과거 데이터 생성, 디지털 트윈 실험에서 같이 쓴다.
시간 단위는 공장 시간 "분"(float)이다.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Protocol

import simpy

from .config import FactoryConfig, MachineConfig

# 설비 상태
RUN = "RUN"            # 가동
IDLE = "IDLE"          # 대기
HANDOVER = "HANDOVER"  # 교대 인수인계로 정지
OFF = "OFF"            # 비근무(어느 교대에도 속하지 않는 시간)


@dataclass(frozen=True)
class SensorReading:
    t: float
    machine: str
    metric: str
    value: float


@dataclass(frozen=True)
class MachineEvent:
    t: float
    machine: str
    type: str
    data: dict[str, Any] = field(default_factory=dict)


class Sink(Protocol):
    def sensor(self, r: SensorReading) -> None: ...
    def event(self, e: MachineEvent) -> None: ...


class ListSink:
    """결과를 목록에 모은다. 테스트와 디지털 트윈 실험용."""

    def __init__(self) -> None:
        self.sensors: list[SensorReading] = []
        self.events: list[MachineEvent] = []

    def sensor(self, r: SensorReading) -> None:
        self.sensors.append(r)

    def event(self, e: MachineEvent) -> None:
        self.events.append(e)


class ShiftCalendar:
    """교대 시간표. 시뮬레이션 0분이 하루 중 몇 분인지 알아야 한다.

    근무 구간 = 교대 시작 + 인수인계 시간 ~ 교대 끝. 인수인계 동안 설비는 멈춘다.
    """

    def __init__(self, cfg: FactoryConfig) -> None:
        st = cfg.start_time
        self.offset = st.hour * 60 + st.minute
        self.shifts = [(s.start_min, s.start_min + s.minutes) for s in cfg.shifts]
        self.windows = [(a + cfg.handover_min, b) for a, b in self.shifts]

    def _around(self, t: float, spans):
        day = math.floor((t + self.offset) / 1440)
        for d in (day - 1, day, day + 1):
            for a, b in spans:
                yield d * 1440 + a - self.offset, d * 1440 + b - self.offset

    def _windows_around(self, t: float):
        return self._around(t, self.windows)

    def stop_reason(self, t: float) -> str:
        """근무가 아닐 때 이유: 교대 시간 안이면 인수인계, 아니면 비근무."""
        in_shift = any(a <= t < b for a, b in self._around(t, self.shifts))
        return HANDOVER if in_shift else OFF

    def shift_end(self, t: float) -> float | None:
        """t가 근무 중이면 연속 근무가 끝나는 시각, 아니면 None.

        교대가 붙어 있으면(주간 끝 = 야간 시작) 하나로 이어서 본다.
        """
        windows = sorted(self._windows_around(t))
        end = None
        for a, b in windows:
            if end is None:
                if a <= t < b:
                    end = b
            elif a <= end:
                end = max(end, b)
        return end

    def next_start(self, t: float) -> float:
        return min(a for a, _ in self._windows_around(t) if a > t)


class Machine:
    def __init__(self, env: simpy.Environment, cfg: FactoryConfig, mc: MachineConfig,
                 cal: ShiftCalendar, sink: Sink, seed: int) -> None:
        self.env, self.cfg, self.mc, self.cal, self.sink = env, cfg, mc, cal, sink
        # 설비마다 독립 난수열: 설비 수가 바뀌어도 다른 설비의 결과가 흔들리지 않게
        self.rng = random.Random(f"{seed}:{mc.id}")
        self.state = OFF
        self._run_acc = 0.0    # 누적 가동 시간(분)
        self._run_since = 0.0  # 지금 가동이 시작된 시각
        self.parts_done = 0
        temp = mc.sensors.get("spindle_temp")
        self.temp = float(temp["ambient"]) if temp else 0.0
        env.process(self._work())
        env.process(self._sensors())

    def run_time(self) -> float:
        """지금까지 누적 가동 시간(분). 같은 시각의 사건 처리 순서와 무관하다."""
        if self.state == RUN:
            return self._run_acc + self.env.now - self._run_since
        return self._run_acc

    def _set_state(self, state: str) -> None:
        if state != self.state:
            if self.state == RUN:
                self._run_acc += self.env.now - self._run_since
            if state == RUN:
                self._run_since = self.env.now
            self.state = state
            self.sink.event(MachineEvent(self.env.now, self.mc.id, "state", {"state": state}))

    def _work(self):
        env = self.env
        cycle = float(self.cfg.products[self.mc.product]["times"][self.mc.process])
        remaining = cycle  # 지금 가공 중인 제품의 남은 가공 시간
        while True:
            end = self.cal.shift_end(env.now)
            if end is None:
                self._set_state(self.cal.stop_reason(env.now))
                yield env.timeout(self.cal.next_start(env.now) - env.now)
                continue
            self._set_state(RUN)
            # 근무가 끝나면(인수인계) 가공을 멈추고, 남은 시간은 다음 근무에 이어서 한다
            step = min(remaining, end - env.now)
            yield env.timeout(step)
            remaining -= step
            if remaining <= 1e-9:
                remaining = cycle
                self.parts_done += 1
                self.sink.event(MachineEvent(env.now, self.mc.id, "part_done",
                                             {"product": self.mc.product, "count": self.parts_done}))

    def _sensors(self):
        env, dt = self.env, self.cfg.sensor_interval_min
        last = self.run_time()
        while True:
            yield env.timeout(dt)
            # 요약값은 "지난 dt분" 것이다: 그 사이에 가동한 시간이 있으면 값을 낸다
            now_run = self.run_time()
            running = now_run - last > 1e-9
            last = now_run
            for metric, p in self.mc.sensors.items():
                if metric == "spindle_temp":
                    # 1차 지연: 가동 중이면 running 온도로, 멈추면 주변 온도로 서서히 간다
                    target = p["running"] if running else p["ambient"]
                    self.temp += (target - self.temp) * (1 - math.exp(-dt / p["tau_min"]))
                    value = self.temp
                else:
                    value = p["base"]
                # 잡음은 멈춘 동안에도 뽑는다: 난수열이 상태 변화와 무관하게 일정하도록
                noise = self.rng.gauss(0.0, p["noise"])
                if running:
                    self.sink.sensor(SensorReading(env.now, self.mc.id, metric, round(value + noise, 4)))


class Factory:
    """공장 전체. run_until로 원하는 시각까지 진행한다."""

    def __init__(self, cfg: FactoryConfig, sink: Sink, seed: int | None = None) -> None:
        self.cfg = cfg
        self.env = simpy.Environment()
        self.calendar = ShiftCalendar(cfg)
        s = cfg.seed if seed is None else seed
        self.machines = [Machine(self.env, cfg, mc, self.calendar, sink, s) for mc in cfg.machines]

    @property
    def now(self) -> float:
        return self.env.now

    def run_until(self, t: float) -> None:
        self.env.run(until=t)
