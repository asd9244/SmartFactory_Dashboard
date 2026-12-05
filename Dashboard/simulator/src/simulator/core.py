"""공장 시뮬레이션 핵심.

입출력(MQTT, DB)을 모른다. 작업지시는 submit()으로 받고, 결과는 Sink에 넘기기만 한다.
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
RUN = "RUN"                  # 가동(가공 중)
IDLE = "IDLE"                # 대기(할 일 없음, 앞 공정 기다림)
SETUP = "SETUP"              # 셋업(제품 교체 준비)
MINOR_STOP = "MINOR_STOP"    # 짧은 정지(소재 걸림 등)
TOOL_CHANGE = "TOOL_CHANGE"  # 공구 교체
HANDOVER = "HANDOVER"        # 교대 인수인계로 정지(계획 정지)
OFF = "OFF"                  # 비근무(어느 교대에도 속하지 않는 시간)

EPS = 1e-9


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


@dataclass(frozen=True)
class Truth:
    """정답 기록. 예지보전 모델은 보지 않고, 평가할 때만 쓴다."""
    t: float
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkOrder:
    """작업지시: LOT 하나의 공정 하나를 설비 하나에서 한다."""
    wo_id: str
    lot_id: str
    seq: int          # 공정 순번 1..(공정 수)
    process: str
    machine: str
    product: str
    qty: int
    material_lot: str = ""


class Sink(Protocol):
    def sensor(self, r: SensorReading) -> None: ...
    def event(self, e: MachineEvent) -> None: ...
    def truth(self, t: Truth) -> None: ...


class ListSink:
    """결과를 목록에 모은다. 테스트와 디지털 트윈 실험용."""

    def __init__(self) -> None:
        self.sensors: list[SensorReading] = []
        self.events: list[MachineEvent] = []
        self.truths: list[Truth] = []

    def sensor(self, r: SensorReading) -> None:
        self.sensors.append(r)

    def event(self, e: MachineEvent) -> None:
        self.events.append(e)

    def truth(self, t: Truth) -> None:
        self.truths.append(t)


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

    def stop_reason(self, t: float) -> str:
        """근무가 아닐 때 이유: 교대 시간 안이면 인수인계, 아니면 비근무."""
        in_shift = any(a <= t < b for a, b in self._around(t, self.shifts))
        return HANDOVER if in_shift else OFF

    def shift_end(self, t: float) -> float | None:
        """t가 근무 중이면 연속 근무가 끝나는 시각, 아니면 None.

        교대가 붙어 있으면(주간 끝 = 야간 시작) 하나로 이어서 본다.
        """
        end = None
        for a, b in sorted(self._around(t, self.windows)):
            if end is None:
                if a <= t < b:
                    end = b
            elif a <= end:
                end = max(end, b)
        return end

    def next_start(self, t: float) -> float:
        return min(a for a, _ in self._around(t, self.windows) if a > t)

    def add_work(self, t: float, minutes: float) -> float:
        """t부터 근무 시간으로 minutes분을 쓰면 끝나는 시각. 인수인계·비근무는 건너뛴다."""
        remaining = minutes
        while True:
            end = self.shift_end(t)
            if end is None:
                t = self.next_start(t)
                continue
            if end - t >= remaining - EPS:
                return t + remaining
            remaining -= end - t
            t = end


@dataclass
class Piece:
    index: int
    defect: str | None = None   # 불량을 만든 설비(숨은 표시). 검사 전에는 아무도 모른다


@dataclass
class Lot:
    lot_id: str
    product: str
    qty: int
    steps_done: int = 0
    pieces: list[Piece] = field(default_factory=list)


class Machine:
    def __init__(self, factory: Factory, mc: MachineConfig, seed: int) -> None:
        self.f, self.mc = factory, mc
        self.env, self.cfg, self.cal, self.sink = factory.env, factory.cfg, factory.calendar, factory.sink
        raw = self.cfg.raw
        # 설비마다 독립 난수열. 공정 판단과 센서 잡음도 서로 나눠서, 한쪽이 바뀌어도 다른 쪽이 흔들리지 않게
        self.rng = random.Random(f"{seed}:{mc.id}:proc")
        self.noise_rng = random.Random(f"{seed}:{mc.id}:sensor")
        self.queue: list[WorkOrder] = []
        self.state = OFF
        self._run_acc = 0.0     # 누적 가동 시간(분)
        self._run_since = 0.0   # 지금 가동이 시작된 시각
        self._wake = self.env.event()
        self.product: str | None = None     # 마지막으로 셋업한 제품
        self.current_wo: WorkOrder | None = None
        self.parts_done = 0
        # 짧은 정지: 가공 시간 기준으로 다음 정지까지 남은 분
        ms = raw["minor_stop"]
        self._stop_mean = 1380.0 / ms["per_day"]
        self._stop_minutes = ms["minutes"]
        self.until_stop = self.rng.expovariate(1 / self._stop_mean)
        # 공구 마모(선반·밀링)
        tool = raw["tool"]
        self.has_tool = mc.process in tool["processes"]
        self.wear = 0.0
        self.tool_life = self._new_tool_life() if self.has_tool else math.inf
        self._over_reported = False
        temp = next((p for p in mc.sensors.values() if "ambient" in p), None)
        self.temp = float(temp["ambient"]) if temp else 0.0
        self.env.process(self._run())
        self.env.process(self._sensors())

    # ---- 상태와 시간 ----
    def run_time(self) -> float:
        """지금까지 누적 가동 시간(분). 같은 시각의 사건 처리 순서와 무관하다."""
        if self.state == RUN:
            return self._run_acc + self.env.now - self._run_since
        return self._run_acc

    def _set_state(self, state: str) -> None:
        if state == self.state:
            return
        if self.state == RUN:
            self._run_acc += self.env.now - self._run_since
        if state == RUN:
            self._run_since = self.env.now
        self.state = state
        data = {"state": state}
        if self.current_wo:
            data["wo_id"] = self.current_wo.wo_id
        self._event("state", data)

    def _event(self, type_: str, data: dict[str, Any]) -> None:
        self.sink.event(MachineEvent(self.env.now, self.mc.id, type_, data))

    def wake(self) -> None:
        if not self._wake.triggered:
            self._wake.succeed()

    def _spend(self, minutes: float, state: str, stoppable: bool = False):
        """근무 시간으로 minutes분 동안 state로 일한다. 인수인계가 오면 멈췄다가 이어서 한다.

        stoppable이면(가공 중) 짧은 정지가 끼어들 수 있다.
        """
        remaining = minutes
        while remaining > EPS:
            end = self.cal.shift_end(self.env.now)
            if end is None:
                self._set_state(self.cal.stop_reason(self.env.now))
                yield self.env.timeout(self.cal.next_start(self.env.now) - self.env.now)
                continue
            if stoppable and self.until_stop <= EPS:
                lo, hi = self._stop_minutes
                yield from self._spend(self.rng.uniform(lo, hi), MINOR_STOP)
                self.until_stop = self.rng.expovariate(1 / self._stop_mean)
                continue
            self._set_state(state)
            step = min(remaining, end - self.env.now)
            if stoppable:
                step = min(step, self.until_stop)
            yield self.env.timeout(step)
            remaining -= step
            if stoppable:
                self.until_stop -= step

    # ---- 작업 ----
    def _next_ready(self) -> WorkOrder | None:
        """대기열에서 먼저 받은 순서대로, 앞 공정이 끝난 LOT의 작업지시."""
        for wo in self.queue:
            if self.f.lots[wo.lot_id].steps_done == wo.seq - 1:
                return wo
        return None

    def _new_tool_life(self) -> float:
        tool = self.cfg.raw["tool"]
        return max(1.0, self.rng.gauss(tool["life_mean"], tool["life_sd"]))

    def _run(self):
        env = self.env
        while True:
            wo = self._next_ready()
            if wo is None:
                end = self.cal.shift_end(env.now)
                self._wake = env.event()
                if end is None:
                    self._set_state(self.cal.stop_reason(env.now))
                    yield self._wake | env.timeout(self.cal.next_start(env.now) - env.now)
                else:
                    self._set_state(IDLE)
                    yield self._wake | env.timeout(end - env.now)
                continue
            self.queue.remove(wo)
            yield from self._do(wo)

    def _do(self, wo: WorkOrder):
        raw = self.cfg.raw
        lot = self.f.lots[wo.lot_id]
        self.current_wo = wo
        self._event("wo_start", {"wo_id": wo.wo_id, "lot_id": wo.lot_id, "seq": wo.seq})
        if self.product != wo.product:
            lo, hi = raw["setup_min"]
            yield from self._spend(self.rng.uniform(lo, hi), SETUP)
            self.product = wo.product
        std = self.cfg.std_time(wo.product, self.mc.process)
        tool = raw["tool"]
        base_rate = raw["defect"]["base_rate"].get(self.mc.process, 0.0)
        for i in range(wo.qty):
            if self.has_tool and self.wear >= tool["replace_every"]:
                yield from self._spend(tool["change_min"], TOOL_CHANGE)
                self._event("tool_change", {"wear": round(self.wear, 2)})
                self.wear, self.tool_life, self._over_reported = 0.0, self._new_tool_life(), False
            over = self.wear > self.tool_life
            cycle = std * (tool["over_limit"]["slowdown"] if over else 1.0)
            yield from self._spend(cycle, RUN, stoppable=True)
            piece = lot.pieces[i]
            self.parts_done += 1
            data = {"wo_id": wo.wo_id, "lot_id": wo.lot_id, "piece": piece.index, "product": wo.product,
                    "cycle_min": round(cycle, 3)}
            if self.mc.process == self.cfg.processes[-1]:
                data.update(self._inspect(piece, wo.product))
            else:
                # 불량 판정 난수는 항상 뽑는다: 이미 불량인 제품이어도 난수열이 일정하도록
                p = base_rate + (tool["over_limit"]["defect_rate"] if over else 0.0)
                if self.rng.random() < p and piece.defect is None:
                    piece.defect = self.mc.id
                    self.sink.truth(Truth(self.env.now, "defect", {
                        "machine": self.mc.id, "lot_id": wo.lot_id, "piece": piece.index,
                        "cause": "tool_wear" if over else "base"}))
                if self.has_tool:
                    self.wear += tool["wear_per_piece"][wo.product]
                    if self.wear > self.tool_life and not self._over_reported:
                        self._over_reported = True
                        self.sink.truth(Truth(self.env.now, "tool_over_limit", {
                            "machine": self.mc.id, "wear": round(self.wear, 2), "life": round(self.tool_life, 2)}))
            self._event("part_done", data)
        lot.steps_done = wo.seq
        self._event("wo_done", {"wo_id": wo.wo_id, "lot_id": wo.lot_id, "seq": wo.seq, "qty": wo.qty})
        self.current_wo = None
        self.f.notify()

    def _inspect(self, piece: Piece, product: str) -> dict[str, Any]:
        """외경을 잰다. 앞 공정에서 생긴 불량은 여기서 공차 밖 치수로 드러난다."""
        ins = self.cfg.raw["inspection"]
        tol, nominal = ins["tolerance_mm"], self.cfg.products[product]["diameter_mm"]
        if piece.defect:
            err = (tol + abs(self.rng.gauss(0, tol / 2)) + 0.001) * self.rng.choice((-1, 1))
        else:
            err = max(-tol, min(tol, self.rng.gauss(0, ins["good_sd_mm"])))
        diameter = round(nominal + err, 4)
        ok = abs(diameter - nominal) <= tol + EPS
        self.sink.sensor(SensorReading(self.env.now, self.mc.id, "diameter", diameter))
        return {"diameter": diameter, "pass": ok}

    # ---- 센서 ----
    def _sensors(self):
        env, dt = self.env, self.cfg.sensor_interval_min
        tool = self.cfg.raw["tool"]
        last = self.run_time()
        while True:
            yield env.timeout(dt)
            # 요약값은 "지난 dt분" 것이다: 그 사이에 가공한 시간이 있으면 값을 낸다
            now_run = self.run_time()
            running = now_run - last > EPS
            last = now_run
            prod = self.product
            for metric, p in self.mc.sensors.items():
                if p.get("per_piece"):
                    continue
                if "ambient" in p:
                    # 1차 지연: 가공 중이면 제품별 running 온도로, 멈추면 주변 온도로 서서히 간다
                    target = p["running"][prod] if running and prod else p["ambient"]
                    self.temp += (target - self.temp) * (1 - math.exp(-dt / p["tau_min"]))
                    value = self.temp
                else:
                    value = p["base"][prod] if prod else 0.0
                    if self.has_tool and metric in tool["sensor_gain"]:
                        value += tool["sensor_gain"][metric] * self.wear / tool["life_mean"]
                # 잡음은 멈춘 동안에도 뽑는다: 난수열이 상태 변화와 무관하게 일정하도록
                noise = self.noise_rng.gauss(0.0, p["noise"])
                if running:
                    self.sink.sensor(SensorReading(env.now, self.mc.id, metric, round(value + noise, 4)))


class Factory:
    """공장 전체. submit으로 작업지시를 받고, run_until로 원하는 시각까지 진행한다."""

    def __init__(self, cfg: FactoryConfig, sink: Sink, seed: int | None = None) -> None:
        self.cfg, self.sink = cfg, sink
        self.env = simpy.Environment()
        self.calendar = ShiftCalendar(cfg)
        s = cfg.seed if seed is None else seed
        self.lots: dict[str, Lot] = {}
        self._seen: set[str] = set()
        self.machines = {mc.id: Machine(self, mc, s) for mc in cfg.machines}

    @property
    def now(self) -> float:
        return self.env.now

    def run_until(self, t: float) -> None:
        """t까지 진행한다. 이미 지난 시각이면 아무것도 하지 않는다."""
        if t > self.env.now:
            self.env.run(until=t)

    def submit(self, wo: WorkOrder) -> bool:
        """작업지시를 받아 해당 설비 대기열에 넣는다. 같은 지시를 두 번 받으면 무시한다."""
        m = self.machines.get(wo.machine)
        if m is None or wo.wo_id in self._seen:
            return False
        self._seen.add(wo.wo_id)
        if wo.lot_id not in self.lots:
            self.lots[wo.lot_id] = Lot(wo.lot_id, wo.product, wo.qty,
                                       pieces=[Piece(i + 1) for i in range(wo.qty)])
        m.queue.append(wo)
        m.wake()
        return True

    def notify(self) -> None:
        """LOT 공정이 끝났음을 모든 설비에 알린다(다음 공정이 시작할 수 있게)."""
        for m in self.machines.values():
            m.wake()
