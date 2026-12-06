"""보전 정책(명세 3절): 사후보전 / 예방보전 / 예지보전. history.simulate에 끼워 쓴다.

정책은 현장에서도 볼 수 있는 것만 본다: 설비 이벤트(상태 변화로 센 가동 시간계, 고장·수리·보전 기록), 센서 값.
시뮬레이터 내부 값(베어링 마모 진행도)이나 정답 표는 보지 않는다.
- 사후보전: 아무것도 하지 않는다(고장 나면 시뮬레이터가 수리한다). policy=None과 같다
- 예방보전: 베어링을 가공 N시간마다 교체한다. 냉각 장치 주기 정비도 고를 수 있다(비교용)
- 예지보전: 예지보전 모델이 경고(RUL <= 경고 기준)를 내면 그 원인의 보전을 한다
보전 명령은 설비가 지금 깎는 제품 하나를 마친 뒤 시작된다(시뮬레이터 규칙).
"""
from __future__ import annotations

from typing import Callable

from simulator.core import Factory

Send = Callable[[str, str], bool]
REPLACED = {("repaired", "cause"), ("maintained", "kind")}


def _replaced_cause(e) -> str | None:
    """이 이벤트가 부품을 새것으로 바꾼 것이면 그 대상(bearing, cooling)."""
    if e.type == "repaired":
        return e.data.get("cause")
    if e.type == "maintained":
        return e.data.get("kind")
    return None


class RunMeter:
    """설비 가동 시간계: 상태 이벤트로 RUN에 머문 시간을 센다."""

    def __init__(self) -> None:
        self.acc: dict[str, float] = {}
        self.run_since: dict[str, float | None] = {}

    def on_state(self, machine: str, t: float, state: str) -> None:
        since = self.run_since.get(machine)
        if since is not None:
            self.acc[machine] = self.acc.get(machine, 0.0) + t - since
        self.run_since[machine] = t if state == "RUN" else None

    def minutes(self, machine: str, now: float) -> float:
        since = self.run_since.get(machine)
        return self.acc.get(machine, 0.0) + (now - since if since is not None else 0.0)


class _Base:
    """센서·이벤트를 받는 쪽(Sink)이면서 매 주기 명령을 내는 쪽."""

    def __init__(self) -> None:
        self.meter = RunMeter()
        self.pending: dict[tuple[str, str], bool] = {}
        self.commands: list[tuple[float, str, str]] = []

    def sensor(self, r) -> None:
        pass

    def truth(self, t) -> None:
        pass

    def event(self, e) -> None:
        if e.type == "state":
            self.meter.on_state(e.machine, e.t, e.data["state"])
        cause = _replaced_cause(e)
        if cause:
            self.pending.pop((e.machine, cause), None)
            self.on_replaced(e.machine, cause, e.t)

    def on_replaced(self, machine: str, cause: str, t: float) -> None:
        pass

    def _order(self, t: float, send: Send, machine: str, cause: str) -> None:
        if self.pending.get((machine, cause)):
            return
        if send(machine, f"maintain_{cause}"):     # 고장 중이면 거절된다 -> 다음 주기에 다시
            self.pending[(machine, cause)] = True
            self.commands.append((t, machine, cause))


class PreventivePolicy(_Base):
    """예방보전: 교체 뒤 가공 시간이 정해진 값에 이르면 보전한다."""

    def __init__(self, cfg, bearing_hours: float | None, cooling_hours: float | None = None) -> None:
        super().__init__()
        faults = cfg.raw.get("faults") or {}
        self.targets: dict[str, list[str]] = {}
        for cause, hours in (("bearing", bearing_hours), ("cooling", cooling_hours)):
            if hours:
                procs = faults.get(cause, {}).get("processes", [])
                self.targets[cause] = [m.id for m in cfg.machines if m.process in procs]
        self.hours = {"bearing": bearing_hours, "cooling": cooling_hours}
        self.last: dict[tuple[str, str], float] = {}

    def on_replaced(self, machine: str, cause: str, t: float) -> None:
        self.last[(machine, cause)] = self.meter.minutes(machine, t)

    def on_tick(self, t: float, factory: Factory, send: Send) -> None:
        for cause, machines in self.targets.items():
            for m in machines:
                if self.meter.minutes(m, t) - self.last.get((m, cause), 0.0) >= self.hours[cause] * 60:
                    self._order(t, send, m, cause)


class PredictivePolicy(_Base):
    """예지보전: 1시간 줄이 나올 때마다 점수를 매기고, 경고(level 2)면 그 원인의 보전을 한다."""

    def __init__(self, cfg, model) -> None:
        super().__init__()
        from ml.features import HourlyBuilder
        from ml.model import MachineScorer
        self.model = model
        self.scorers = {m.id: MachineScorer(model, m.id) for m in cfg.machines}
        self.want: dict[str, str] = {}
        self.scores = []
        self.builder = HourlyBuilder.for_config(cfg, on_row=self._row)

    def _row(self, row) -> None:
        sc = self.scorers[row.machine].push(row)
        self.scores.append(sc)
        if sc.level == 2 and sc.cause:
            self.want[row.machine] = sc.cause

    def sensor(self, r) -> None:
        self.builder.sensor(r)

    def event(self, e) -> None:
        self.builder.event(e)
        super().event(e)

    def on_replaced(self, machine: str, cause: str, t: float) -> None:
        if self.want.get(machine) == cause:
            del self.want[machine]

    def on_tick(self, t: float, factory: Factory, send: Send) -> None:
        for m, cause in list(self.want.items()):
            self._order(t, send, m, cause)
