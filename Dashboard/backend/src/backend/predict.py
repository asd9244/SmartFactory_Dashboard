"""납기 예측(결정 0016). 입출력 없음.

남은 작업지시를 지금 배정된 설비 대기열에 다시 줄 세워, 끝나는 시각을 계산한다.
시뮬레이터와 같은 규칙을 쓴다: 설비는 받은 순서대로 보되, 앞 공정이 끝난 LOT부터 한다.
난수는 쓰지 않는다: 가공 시간은 표준 시간, 셋업은 평균, 고장 수리는 원인별 평균 수리 시간.
기다린 이유(고장 수리, 대기열)를 함께 남겨 "왜 늦는지"를 화면에 보여 준다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from simulator.core import ShiftCalendar

BREAKDOWN = "BREAKDOWN"
MAINT = "MAINT"
SETUP = "SETUP"


@dataclass(frozen=True)
class MachineNow:
    id: str
    state: str | None
    since: float                 # 지금 상태가 시작된 시각(분)
    cause: str | None = None     # 고장 원인(BREAKDOWN) 또는 보전 대상(MAINT)
    product: str | None = None   # 마지막으로 셋업한 제품


@dataclass(frozen=True)
class OpenWo:
    """아직 끝나지 않은 작업지시."""
    wo_id: str
    lot_id: str
    seq: int
    machine: str
    product: str
    qty: int
    produced: int
    started: bool
    ready_at: float | None   # 앞 공정이 끝난 시각(분). 1공정이면 자재를 내준 시각. 앞 공정이 아직이면 None


@dataclass(frozen=True)
class Wait:
    kind: str                # breakdown(고장 수리 대기) | maintenance(계획 보전 대기) | queue(대기열) | material(자재 입고 대기)
    where: str               # 설비 ID 또는 자재 이름
    minutes: float


@dataclass
class WoForecast:
    start: float
    end: float
    wait: Wait | None


@dataclass
class Forecast:
    wo: dict[str, WoForecast] = field(default_factory=dict)
    machine_free: dict[str, float] = field(default_factory=dict)       # 대기열이 다 끝나는 시각
    machine_product: dict[str, str | None] = field(default_factory=dict)
    repair_until: dict[str, float] = field(default_factory=dict)       # 고장·보전 중인 설비가 다시 도는 예상 시각
    machine_work: dict[str, float] = field(default_factory=dict)       # 남은 작업 시간(가공 + 셋업 + 남은 수리, 분)

    def lot_end(self, lot_wos: list[str]) -> float | None:
        ends = [self.wo[w].end for w in lot_wos if w in self.wo]
        return max(ends) if ends and len(ends) == len(lot_wos) else None


def forecast(now: float, machines: list[MachineNow], wos: list[OpenWo], cal: ShiftCalendar,
             std_time: Callable[[str, str], float], process_of: dict[str, str], setup_est: float,
             repair_est: dict[str, float]) -> Forecast:
    """wos는 설비가 받은 순서(하달 순서)대로 준다.
    repair_est: 고장 원인별 평균 수리 시간(분). 계획 보전은 "maint_<대상>" 키로 보전 시간을 준다."""
    out = Forecast()
    avail: dict[str, float] = {}
    product: dict[str, str | None] = {}
    down_since: dict[str, float] = {}
    for m in machines:
        t = now
        if m.state in (BREAKDOWN, MAINT):
            key = (m.cause or "") if m.state == BREAKDOWN else f"maint_{m.cause}"
            t = max(now, m.since + repair_est.get(key, 0.0))
            out.repair_until[m.id] = t
            down_since[m.id] = m.since
        avail[m.id], product[m.id] = t, m.product
        out.machine_work[m.id] = t - now
    state_of = {m.id: m for m in machines}

    # 설비별 대기열. 이미 시작한 작업지시가 맨 앞
    queues: dict[str, list[OpenWo]] = {m.id: [] for m in machines}
    for w in wos:
        queues.setdefault(w.machine, []).append(w)
    for q in queues.values():
        q.sort(key=lambda w: not w.started)
    step_end: dict[tuple[str, int], float] = {}

    def ready(w: OpenWo) -> float | None:
        if w.started:
            return now
        if w.ready_at is not None:
            return w.ready_at
        return step_end.get((w.lot_id, w.seq - 1))

    while True:
        best = None   # (시작 시각, 설비, 대기열 안 위치, 준비된 시각)
        for m, q in queues.items():
            if not q:
                continue
            t = avail.get(m, now)
            cands = [(r, i) for i, w in enumerate(q) if (r := ready(w)) is not None]
            if not cands:
                continue
            ready_now = [(r, i) for r, i in cands if r <= t]
            r, i = min(ready_now, key=lambda x: x[1]) if ready_now else min(cands)
            start = max(t, r)
            if best is None or start < best[0]:
                best = (start, m, i, r)
        if best is None:
            break
        start, m, i, r = best
        w = queues[m].pop(i)
        start = cal.add_work(start, 0)
        work = (w.qty - w.produced) * std_time(w.product, process_of[m])
        st = state_of.get(m)
        if w.started and w.produced == 0 and st and st.state == SETUP:
            work += max(0.0, setup_est - (now - st.since))
        elif not w.started and product.get(m) != w.product:
            work += setup_est
        end = cal.add_work(start, work)
        out.machine_work[m] = out.machine_work.get(m, 0.0) + work
        # 기다린 이유: 고장 수리가 끝나기를 기다렸는지, 앞선 작업 때문인지.
        # 고장 대기 시간은 기다린 구간 중 고장 난 때부터 수리 완료까지와 겹치는 부분만 센다
        # (고장 전부터 대기열에 있던 시간까지 고장 탓으로 돌리지 않는다).
        wait = None
        waited = start - r
        rep = out.repair_until.get(m)
        down = min(start, rep) - max(r, down_since[m]) if rep is not None else 0.0
        if down > 1e-6:
            wait = Wait("maintenance" if st and st.state == MAINT else "breakdown", m, down)
        elif waited > 1e-6:
            wait = Wait("queue", m, waited)
        out.wo[w.wo_id] = WoForecast(start, end, wait)
        step_end[(w.lot_id, w.seq)] = end
        avail[m], product[m] = end, w.product
    out.machine_free = avail
    out.machine_product = product
    return out
