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
BREAKDOWN = "BREAKDOWN"      # 고장 정지(수리 중)
MAINT = "MAINT"              # 계획 보전(계획 정지). 결정 0006

# 고장 원인
RANDOM, BEARING, COOLING = "random", "bearing", "cooling"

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


@dataclass(frozen=True)
class FaultCommand:
    """제어 화면에서 넣는 고장·조짐과 계획 보전 명령.

    kind: breakdown(돌발 고장 지금) | bearing(베어링 마모 빠르게) | cooling(냉각 이상 시작)
        | maintain_bearing(베어링 교체) | maintain_cooling(냉각 장치 정비).
    보전은 지금 깎는 제품 하나를 마친 뒤 시작한다(가공 중인 제품을 버리지 않는다).
    """
    cmd_id: str
    machine: str
    kind: str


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


_INF_KEYS = {"tool_life", "until_random", "until_cooling"}


def _num(v: Any) -> Any:
    """JSON에 담을 수 있게: 무한대는 None."""
    return None if isinstance(v, float) and math.isinf(v) else v


def _wo_dict(w: WorkOrder) -> dict[str, Any]:
    return {"wo_id": w.wo_id, "lot_id": w.lot_id, "seq": w.seq, "process": w.process, "machine": w.machine,
            "product": w.product, "qty": w.qty, "material_lot": w.material_lot}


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
        self._state_wo: str | None = None    # 마지막 상태 이벤트에 적은 작업지시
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
        # 고장. 난수열을 따로 둬서 고장이 공정 판단(셋업 시간, 불량 등) 난수에 영향을 주지 않게
        self.fault_rng = random.Random(f"{seed}:{mc.id}:fault")
        self.faults = raw.get("faults") or {}
        self._kick = self.env.event()          # 버튼으로 넣은 고장·조짐을 바로 반영하려고 기다림을 깨운다
        self.pending_breakdown: str | None = None
        self.pending_maint: str | None = None     # 보전 명령을 받았고 아직 시작하지 않은 것(bearing | cooling)
        fr = self.faults.get("random")
        self.until_random = self.fault_rng.expovariate(1 / (fr["mtbf_hours"] * 60)) if fr else math.inf
        fb = self.faults.get("bearing")
        self.has_bearing = bool(fb) and mc.process in fb["processes"]
        self.bearing_p, self.bearing_rate = 0.0, 0.0      # 진행도 0~1, 가공 1분당 증가량
        if self.has_bearing:
            self._new_bearing()
        fc = self.faults.get("cooling")
        self.has_cooling = bool(fc) and mc.process in fc["processes"]
        self.cool_active, self.cool_p, self.cool_rate = False, 0.0, 0.0
        self.until_cooling = self._next_cooling() if self.has_cooling else math.inf
        # 디지털 트윈(결정 0025): 되살린 상태. 고장·보전 중이던 것과 가공하다 만 작업지시
        self._down: tuple[str, str, float, float] | None = None   # (breakdown|maint, 원인, 끝나는 시각, 전체 분)
        self._resume: tuple[str, str, float, float] | None = None  # (breakdown|maint, 원인, 남은 분, 전체 분)
        self._skip: dict[str, int] = {}     # 작업지시 -> 이미 깎은 개수
        self._cur_done = 0                  # 지금 작업지시에서 깎은 개수
        self.env.process(self._run())
        self.env.process(self._sensors())

    # ---- 상태와 시간 ----
    def run_time(self) -> float:
        """지금까지 누적 가동 시간(분). 같은 시각의 사건 처리 순서와 무관하다."""
        if self.state == RUN:
            return self._run_acc + self.env.now - self._run_since
        return self._run_acc

    def _set_state(self, state: str, **extra: Any) -> None:
        wo_id = self.current_wo.wo_id if self.current_wo else None
        # 상태가 같아도 작업지시가 바뀌면 알린다(셋업 없이 이어서 가공할 때 어느 작업지시인지 맞게)
        if state == self.state and wo_id == self._state_wo:
            return
        self._state_wo = wo_id
        if self.state == RUN:
            self._run_acc += self.env.now - self._run_since
        if state == RUN:
            self._run_since = self.env.now
        self.state = state
        data = {"state": state, **extra}
        if self.current_wo:
            data["wo_id"] = self.current_wo.wo_id
        self._event("state", data)

    def _event(self, type_: str, data: dict[str, Any]) -> None:
        self.sink.event(MachineEvent(self.env.now, self.mc.id, type_, data))

    def wake(self) -> None:
        if not self._wake.triggered:
            self._wake.succeed()

    def _wait(self, delay: float):
        """delay분 기다린다. 버튼으로 고장·조짐이 들어오면 일찍 깬다. 실제로 지난 시간을 돌려준다."""
        if self._kick.triggered:
            self._kick = self.env.event()
        t0 = self.env.now
        yield self.env.timeout(delay) | self._kick
        return self.env.now - t0

    def _spend(self, minutes: float, state: str, stoppable: bool = False):
        """근무 시간으로 minutes분 동안 state로 일한다. 인수인계가 오면 멈췄다가 이어서 한다.

        stoppable이면(가공 중) 짧은 정지와 고장이 끼어들 수 있다. 고장 조짐도 이때만 진행한다.
        """
        remaining = minutes
        while remaining > EPS:
            if self.pending_breakdown:
                yield from self._breakdown(self.pending_breakdown)
                continue
            end = self.cal.shift_end(self.env.now)
            if end is None:
                self._set_state(self.cal.stop_reason(self.env.now))
                yield from self._wait(self.cal.next_start(self.env.now) - self.env.now)
                continue
            if stoppable:
                cause = self._fault_due()
                if cause:
                    yield from self._breakdown(cause)
                    continue
                if self.until_stop <= EPS:
                    lo, hi = self._stop_minutes
                    yield from self._spend(self.rng.uniform(lo, hi), MINOR_STOP)
                    self.until_stop = self.rng.expovariate(1 / self._stop_mean)
                    continue
            self._set_state(state)
            step = min(remaining, end - self.env.now)
            if stoppable:
                step = min(step, self.until_stop, self._time_to_fault())
            spent = yield from self._wait(step)
            remaining -= spent
            if stoppable:
                self.until_stop -= spent
                self._age(spent)

    # ---- 고장 ----
    def _new_bearing(self) -> None:
        life = self.faults["bearing"]["life_hours"]
        hours = max(life["min"], self.fault_rng.gauss(life["mean"], life["sd"]))
        self.bearing_p, self.bearing_rate = 0.0, 1 / (hours * 60)
        self.sink.truth(Truth(self.env.now, "bearing_installed", {"machine": self.mc.id, "life_hours": round(hours, 2)}))

    def _next_cooling(self) -> float:
        return self.fault_rng.expovariate(1 / (self.faults["cooling"]["onset_hours"] * 60))

    def _start_cooling(self, rise_min: float, injected: bool = False) -> None:
        self.cool_active, self.cool_p, self.cool_rate = True, 0.0, 1 / rise_min
        self.sink.truth(Truth(self.env.now, "cooling_onset", {
            "machine": self.mc.id, "rise_hours": round(rise_min / 60, 2), "injected": injected}))

    def _time_to_fault(self) -> float:
        """가공 시간으로 다음 고장 관련 사건(고장, 냉각 이상 시작)까지 남은 분."""
        t = self.until_random
        if self.has_bearing:
            t = min(t, (1 - self.bearing_p) / self.bearing_rate)
        if self.has_cooling:
            t = min(t, (1 - self.cool_p) / self.cool_rate if self.cool_active else self.until_cooling)
        return max(t, 0.0)

    def _age(self, run_min: float) -> None:
        """가공한 시간만큼 고장 조짐을 진행시킨다."""
        self.until_random -= run_min
        if self.has_bearing:
            self.bearing_p = min(1.0, self.bearing_p + run_min * self.bearing_rate)
        if self.has_cooling:
            if self.cool_active:
                self.cool_p = min(1.0, self.cool_p + run_min * self.cool_rate)
            else:
                self.until_cooling -= run_min

    def _fault_due(self) -> str | None:
        """지금 고장 나야 하면 그 원인. 냉각 이상이 시작될 때가 되면 시작만 시킨다(정지는 아님)."""
        if self.has_cooling and not self.cool_active and self.until_cooling <= EPS:
            lo, hi = self.faults["cooling"]["rise_hours"]
            self._start_cooling(self.fault_rng.uniform(lo, hi) * 60)
        if self.until_random <= EPS:
            return RANDOM
        if self.has_bearing and self.bearing_p >= 1 - EPS:
            return BEARING
        if self.has_cooling and self.cool_active and self.cool_p >= 1 - EPS:
            return COOLING
        return None

    def _breakdown(self, cause: str):
        """고장 정지 -> 수리(달력 시간, 교대와 무관) -> 원인을 되돌린다."""
        self.pending_breakdown = None
        lo, hi = self.faults[cause]["repair_hours"]
        repair = self.fault_rng.uniform(lo, hi) * 60
        self._event("breakdown", {"cause": cause})
        self._set_state(BREAKDOWN, cause=cause)
        self.sink.truth(Truth(self.env.now, "breakdown", {"machine": self.mc.id, "cause": cause,
                                                          "repair_min": round(repair, 2)}))
        yield from self._repair(cause, repair, repair)

    def _repair(self, cause: str, wait: float, repair: float):
        """수리 중 wait분 기다린 뒤 원인을 되돌린다. repair는 이번 수리의 전체 시간."""
        self._down = ("breakdown", cause, self.env.now + wait, repair)
        yield self.env.timeout(wait)
        self._down = None
        if cause == RANDOM:
            self.until_random = self.fault_rng.expovariate(1 / (self.faults["random"]["mtbf_hours"] * 60))
        elif cause == BEARING:
            self._new_bearing()
        elif cause == COOLING:
            self.cool_active, self.cool_p = False, 0.0
            self.until_cooling = self._next_cooling()
        self._event("repaired", {"cause": cause, "repair_min": round(repair, 2)})

    def _maintain(self):
        """계획 보전: 달력 시간으로 정해진 시간 동안 멈추고, 대상 부품을 새것으로 돌린다.
        냉각 장치는 이상이 진행 중일 때만 되돌릴 것이 있다(시작 시점은 무작위라 정비해도 다음 시작이 늦춰지지 않는다)."""
        kind, self.pending_maint = self.pending_maint, None
        minutes = self.faults["maintenance"][kind]["hours"] * 60
        if kind == BEARING:
            remain = (1 - self.bearing_p) / self.bearing_rate / 60
        else:
            remain = (1 - self.cool_p) / self.cool_rate / 60 if self.cool_active else None
        self._event("maintenance", {"kind": kind})
        self._set_state(MAINT, cause=kind)
        self.sink.truth(Truth(self.env.now, "maintenance", {
            "machine": self.mc.id, "kind": kind,
            "remaining_hours": None if remain is None else round(remain, 2)}))
        yield from self._maint_wait(kind, minutes, minutes)

    def _maint_wait(self, kind: str, wait: float, minutes: float):
        self._down = ("maint", kind, self.env.now + wait, minutes)
        yield self.env.timeout(wait)
        self._down = None
        if kind == BEARING:
            self._new_bearing()
        elif self.cool_active:
            self.cool_active, self.cool_p = False, 0.0
            self.until_cooling = self._next_cooling()
        self._event("maintained", {"kind": kind, "maint_min": round(minutes, 2)})

    def inject(self, kind: str) -> bool:
        """제어 화면 버튼. 해당 설비에 맞지 않거나 이미 고장 중이면 False."""
        if self.state in (BREAKDOWN, MAINT):
            return False
        inj = self.faults.get("inject", {})
        if kind.startswith("maintain_"):
            target = kind.removeprefix("maintain_")
            ok = (target == BEARING and self.has_bearing) or (target == COOLING and self.has_cooling)
            if not ok or self.pending_maint or "maintenance" not in self.faults:
                return False
            self.pending_maint = target
        elif kind == "breakdown" and "random" in self.faults:
            self.pending_breakdown = RANDOM
        elif kind == "bearing" and self.has_bearing:
            # 진행도는 이어 가고(진동이 튀지 않게), 남은 수명만 줄인다
            self.bearing_rate = max(self.bearing_rate, (1 - self.bearing_p) / (inj["bearing_hours"] * 60))
        elif kind == "cooling" and self.has_cooling:
            if self.cool_active:
                self.cool_rate = max(self.cool_rate, (1 - self.cool_p) / (inj["cooling_hours"] * 60))
            else:
                self._start_cooling(inj["cooling_hours"] * 60, injected=True)
        else:
            return False
        self.sink.truth(Truth(self.env.now, "inject", {"machine": self.mc.id, "kind": kind}))
        if not self._kick.triggered:
            self._kick.succeed()
        self.wake()
        return True

    # ---- 디지털 트윈: 상태 요약과 되살리기(결정 0025) ----
    _KEEP = ("product", "wear", "tool_life", "_over_reported", "until_stop", "until_random", "bearing_p",
             "bearing_rate", "cool_active", "cool_p", "cool_rate", "until_cooling", "temp",
             "pending_breakdown", "pending_maint")

    def snapshot(self) -> dict[str, Any]:
        """지금 상태 요약. 난수열 상태는 담지 않는다(트윈은 자기 시드로 앞으로를 뽑는다)."""
        d: dict[str, Any] = {k: _num(getattr(self, k)) for k in self._KEEP}
        d["queue"] = [_wo_dict(w) for w in self.queue]
        d["current"] = _wo_dict(self.current_wo) if self.current_wo else None
        d["current_done"] = self._cur_done if self.current_wo else 0
        d["down"] = None
        if self._down:
            kind, cause, end, total = self._down
            d["down"] = [kind, cause, max(0.0, end - self.env.now), total]
        return d

    def restore(self, d: dict[str, Any]) -> None:
        """snapshot()으로 만든 요약을 넣는다. 공장을 돌리기 전에 부른다."""
        for k in self._KEEP:
            if k in d:
                v = d[k]
                setattr(self, k, math.inf if v is None and k in _INF_KEYS else v)
        wos = ([WorkOrder(**d["current"])] if d.get("current") else []) + [WorkOrder(**w) for w in d.get("queue", [])]
        if d.get("current") and d.get("current_done"):
            self._skip[d["current"]["wo_id"]] = int(d["current_done"])
        self.queue = wos
        if d.get("down"):
            kind, cause, left, total = d["down"]
            self._resume = (kind, cause, float(left), float(total))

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
            if self._resume:
                kind, cause, left, total = self._resume
                self._resume = None
                if kind == "breakdown":
                    self._set_state(BREAKDOWN, cause=cause)
                    yield from self._repair(cause, left, total)
                else:
                    self._set_state(MAINT, cause=cause)
                    yield from self._maint_wait(cause, left, total)
                continue
            if self.pending_breakdown:
                yield from self._breakdown(self.pending_breakdown)
                continue
            if self.pending_maint:
                yield from self._maintain()
                continue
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
                if self._kick.triggered:
                    self._kick = env.event()
                continue
            self.queue.remove(wo)
            yield from self._do(wo)

    def _do(self, wo: WorkOrder):
        raw = self.cfg.raw
        lot = self.f.lots[wo.lot_id]
        self.current_wo = wo
        self._event("wo_start", {"wo_id": wo.wo_id, "lot_id": wo.lot_id, "seq": wo.seq, "product": wo.product})
        if self.product != wo.product:
            lo, hi = raw["setup_min"]
            yield from self._spend(self.rng.uniform(lo, hi), SETUP)
            self.product = wo.product
        std = self.cfg.std_time(wo.product, self.mc.process)
        tool = raw["tool"]
        base_rate = raw["defect"]["base_rate"].get(self.mc.process, 0.0)
        self._cur_done = self._skip.pop(wo.wo_id, 0)
        for i in range(self._cur_done, wo.qty):
            if self.pending_maint:
                yield from self._maintain()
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
                hot = self.has_cooling and self.cool_active and self.cool_p >= self.faults["cooling"]["defect_from"]
                p = (base_rate + (tool["over_limit"]["defect_rate"] if over else 0.0)
                     + (self.faults["cooling"]["defect_rate"] if hot else 0.0))
                if self.rng.random() < p and piece.defect is None:
                    piece.defect = self.mc.id
                    self.sink.truth(Truth(self.env.now, "defect", {
                        "machine": self.mc.id, "lot_id": wo.lot_id, "piece": piece.index,
                        "cause": "tool_wear" if over else "cooling" if hot else "base"}))
                if self.has_tool:
                    self.wear += tool["wear_per_piece"][wo.product]
                    if self.wear > self.tool_life and not self._over_reported:
                        self._over_reported = True
                        self.sink.truth(Truth(self.env.now, "tool_over_limit", {
                            "machine": self.mc.id, "wear": round(self.wear, 2), "life": round(self.tool_life, 2)}))
            self._cur_done = i + 1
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
                    if running and prod and self.has_cooling and metric == "coolant_temp" and self.cool_active:
                        target += self.faults["cooling"]["temp_rise"] * self.cool_p
                    self.temp += (target - self.temp) * (1 - math.exp(-dt / p["tau_min"]))
                    value = self.temp
                else:
                    value = p["base"][prod] if prod else 0.0
                    if self.has_tool and metric in tool["sensor_gain"]:
                        value += tool["sensor_gain"][metric] * self.wear / tool["life_mean"]
                    if self.has_bearing and metric in self.faults["bearing"]["sensor_gain"]:
                        k = self.faults["bearing"]["curve"]   # 점점 빠르게: (e^(kp)-1)/(e^k-1)
                        value += (self.faults["bearing"]["sensor_gain"][metric]
                                  * math.expm1(k * self.bearing_p) / math.expm1(k))
                # 잡음은 멈춘 동안에도 뽑는다: 난수열이 상태 변화와 무관하게 일정하도록
                noise = self.noise_rng.gauss(0.0, p["noise"])
                if running:
                    self.sink.sensor(SensorReading(env.now, self.mc.id, metric, round(value + noise, 4)))


class Factory:
    """공장 전체. submit으로 작업지시를 받고, run_until로 원하는 시각까지 진행한다."""

    def __init__(self, cfg: FactoryConfig, sink: Sink, seed: int | None = None, start_t: float = 0.0) -> None:
        self.cfg, self.sink = cfg, sink
        self.env = simpy.Environment(initial_time=start_t)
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

    def inject(self, cmd: FaultCommand) -> bool:
        """제어 화면에서 넣은 고장·조짐. 같은 명령을 두 번 받으면 무시한다."""
        m = self.machines.get(cmd.machine)
        if m is None or cmd.cmd_id in self._seen:
            return False
        self._seen.add(cmd.cmd_id)
        return m.inject(cmd.kind)

    def snapshot(self) -> dict[str, Any]:
        """디지털 트윈용 지금 상태 요약(결정 0025): 설비별 상태와 아직 공정이 남은 LOT."""
        last = len(self.cfg.processes)
        lots = [{"lot_id": lt.lot_id, "product": lt.product, "qty": lt.qty, "steps_done": lt.steps_done,
                 "defects": [[p.index, p.defect] for p in lt.pieces if p.defect]}
                for lt in self.lots.values() if lt.steps_done < last]
        return {"t": self.env.now, "machines": {m: mm.snapshot() for m, mm in self.machines.items()}, "lots": lots}

    @classmethod
    def from_snapshot(cls, cfg: FactoryConfig, sink: Sink, snap: dict[str, Any], seed: int | None = None) -> Factory:
        """요약에서 공장을 다시 만든다. 요약에 없는 설비(예: 실험으로 늘린 설비)는 새 설비로 시작한다."""
        f = cls(cfg, sink, seed, start_t=float(snap["t"]))
        for d in snap.get("lots", []):
            lot = Lot(d["lot_id"], d["product"], int(d["qty"]), int(d["steps_done"]),
                      [Piece(i + 1) for i in range(int(d["qty"]))])
            for idx, by in d.get("defects", []):
                lot.pieces[int(idx) - 1].defect = by
            f.lots[lot.lot_id] = lot
        for m, d in snap.get("machines", {}).items():
            if m in f.machines:
                f.machines[m].restore(d)
                for w in f.machines[m].queue:
                    f._seen.add(w.wo_id)
                    if w.lot_id not in f.lots:
                        f.lots[w.lot_id] = Lot(w.lot_id, w.product, w.qty, w.seq - 1,
                                               [Piece(i + 1) for i in range(w.qty)])
        return f

    def notify(self) -> None:
        """LOT 공정이 끝났음을 모든 설비에 알린다(다음 공정이 시작할 수 있게)."""
        for m in self.machines.values():
            m.wake()
