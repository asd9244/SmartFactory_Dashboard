"""스케줄러(5일차): 아직 설비에 보내지 않은 작업지시의 순서와 설비를 정한다. 입출력 없음.

- 시간은 "근무 시간 축"(지금부터 센 근무 분)으로 계산한다. 인수인계·비근무는 건너뛴다.
- 이미 설비에 보낸 작업(고정)은 납기 예측(predict.forecast)으로 끝나는 시각을 구해 출발점으로 쓴다.
- 목표: 납기 지연(분, 납기를 안전 여유만큼 앞당겨 셈) x 지연 무게 + 셋업(분) x 셋업 무게 + LOT 완료 시각 x 아주 작은 무게(같으면 빨리 끝내기).
- EDD: 납기 빠른 LOT부터, 공정마다 가장 먼저 끝나는 설비에 붙인다(비교 기준).
- CP-SAT: OR-Tools. 같은 시드 -> 같은 결과가 되도록 작업자 1개, 계산량 한도는 시간이 아니라 결정적 계산 단계로 건다.
  EDD 답을 힌트로 주고, 끝나면 둘 중 목표 값이 작은 쪽을 쓴다(CP-SAT이 EDD보다 나빠지지 않게).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from simulator.core import ShiftCalendar


@dataclass(frozen=True)
class Op:
    """아직 보내지 않은 작업지시 하나."""
    wo_id: str
    lot_id: str
    seq: int
    product: str
    machines: tuple[str, ...]     # 맡을 수 있는 설비
    work: float                   # 가공 시간(분, 셋업 제외)
    due: float                    # 그 LOT 주문의 납기(시뮬레이션 분)
    ready: float | None           # 시작할 수 있는 시각(분). 앞 공정도 아직 안 보냈으면 None
    last: bool                    # LOT의 마지막 공정인지(납기 지연을 여기서 센다)


@dataclass
class Slot:
    machine: str
    start: float                  # 시뮬레이션 분(달력)
    end: float
    setup: bool


@dataclass
class Result:
    method: str
    slots: dict[str, Slot] = field(default_factory=dict)
    tardy_min: float = 0.0        # LOT별 예상 지연 합(근무 분)
    setup_min: float = 0.0
    objective: float = 0.0
    status: str = ""


class WorkAxis:
    """달력 시각 <-> 지금부터 센 근무 분."""

    def __init__(self, cal: ShiftCalendar, now: float) -> None:
        self.cal, self.now = cal, now
        self.spans: list[tuple[float, float, float]] = []   # (달력 시작, 달력 끝, 그 시작까지 근무 분)

    def _extend(self, until: float) -> None:
        t = self.spans[-1][1] if self.spans else self.now
        acc = self.spans[-1][2] + (self.spans[-1][1] - self.spans[-1][0]) if self.spans else 0.0
        while t < until:
            end = self.cal.shift_end(t)
            if end is None:
                t = self.cal.next_start(t)
                continue
            self.spans.append((t, end, acc))
            acc += end - t
            t = end

    def to_work(self, t: float) -> float:
        if t <= self.now:
            return t - self.now           # 지난 시각(이미 지난 납기)은 달력 분 그대로 음수로
        self._extend(t)
        w = 0.0
        for a, b, acc in self.spans:
            if t <= a:
                return acc
            if t <= b:
                return acc + t - a
            w = acc + b - a
        return w

    def to_cal(self, w: float) -> float:
        return self.cal.add_work(self.now, max(0.0, w))


def _setup(prev: str | None, product: str, setup_est: float) -> float:
    return 0.0 if prev == product else setup_est


def _evaluate(ops: list[Op], assign: dict[str, tuple[str, float, float, bool]], weights: dict) -> tuple[float, float, float]:
    tardy = setup = comp = 0.0
    for o in ops:
        m, s, e, su = assign[o.wo_id]
        if su:
            setup += 1
        if o.last:
            tardy += max(0.0, e - o.due)
            comp += e
    return tardy, setup, comp


def edd(ops: list[Op], free: dict[str, float], product: dict[str, str | None], setup_est: float,
        lot_order: list[str] | None = None) -> dict[str, tuple[str, float, float, bool]]:
    """근무 시간 축에서 계획. 반환: wo_id -> (설비, 시작, 끝, 셋업 여부). lot_order가 없으면 납기 순."""
    free, product = dict(free), dict(product)
    by_lot: dict[str, list[Op]] = {}
    for o in ops:
        by_lot.setdefault(o.lot_id, []).append(o)
    order = lot_order or sorted(by_lot, key=lambda lt: (min(o.due for o in by_lot[lt]), lt))
    out = {}
    for lt in order:
        ready = None
        for o in sorted(by_lot[lt], key=lambda o: o.seq):
            r = o.ready if o.ready is not None else ready
            best = None
            for m in o.machines:
                su = _setup(product.get(m), o.product, setup_est)
                s = max(r, free.get(m, 0.0))
                e = s + su + o.work
                if best is None or (e, s, m) < (best[2], best[1], best[0]):
                    best = (m, s, e, su > 0)
            m, s, e, su = best
            free[m], product[m] = e, o.product
            out[o.wo_id] = best
            ready = e
    return out


def solve(method: str, ops: list[Op], now: float, cal: ShiftCalendar, machine_free: dict[str, float],
          machine_product: dict[str, str | None], setup_est: float, settings: dict) -> Result:
    """ops를 계획한다. machine_free: 설비가 고정 작업을 마치는 시각(달력 분)."""
    axis = WorkAxis(cal, now)
    w = settings.get("weights", {})
    weights = {"tardiness": float(w.get("tardiness", 10)), "setup": float(w.get("setup", 1)),
               "completion": float(w.get("completion", 0.01))}
    free = {m: max(0.0, axis.to_work(t)) for m, t in machine_free.items()}
    margin = float(settings.get("due_margin_hours", 0)) * 60   # 안전 여유: 납기를 이만큼 앞당겨 계획한다
    wops = [Op(o.wo_id, o.lot_id, o.seq, o.product, o.machines, o.work, axis.to_work(o.due - margin),
               None if o.ready is None else max(0.0, axis.to_work(o.ready)), o.last) for o in ops]
    res = Result(method)
    if not wops:
        res.status = "empty"
        return res
    best = edd(wops, free, machine_product, setup_est)
    res.status = "edd"
    if method == "cpsat":
        sol, status = _cpsat(wops, free, machine_product, setup_est, weights, settings.get("cpsat", {}), best)
        if sol is not None and _score(wops, sol, setup_est, weights) < _score(wops, best, setup_est, weights) - 1e-6:
            best = sol
        res.status = status
    tardy, n_setup, _ = _evaluate(wops, best, weights)
    res.tardy_min, res.setup_min = tardy, n_setup * setup_est
    res.objective = _score(wops, best, setup_est, weights)
    for wid, (m, s, e, su) in best.items():
        res.slots[wid] = Slot(m, axis.to_cal(s), axis.to_cal(e), su)
    return res


def _score(ops, assign, setup_est, weights) -> float:
    tardy, n_setup, comp = _evaluate(ops, assign, weights)
    return weights["tardiness"] * tardy + weights["setup"] * n_setup * setup_est + weights["completion"] * comp


def _cpsat(ops: list[Op], free: dict[str, float], product: dict[str, str | None], setup_est: float,
           weights: dict, params: dict, hint: dict):
    """작업 하나 = [시작(셋업 시작) ~ 끝(가공 끝)]. 셋업이 있으면 끝 = 시작 + 셋업 + 가공.
    셋업 여부는 그 설비에서 바로 앞 작업의 제품(처음이면 고정 작업의 마지막 제품)과 다른지로 정해진다."""
    from ortools.sat.python import cp_model

    SCALE = 100   # 목표 무게를 정수로
    su = int(round(setup_est))
    total = sum(o.work for o in ops) + su * len(ops)
    horizon = int(math.ceil(max(free.values(), default=0) + max((o.ready or 0) for o in ops) + total)) + 1
    top = horizon + su + int(math.ceil(max(o.work for o in ops)))          # 끝 시각의 상한
    late_top = top + max(0, -int(math.floor(min(o.due for o in ops))))    # 지연의 상한(이미 지난 납기 포함)
    md = cp_model.CpModel()
    start, end, pres, has_su = {}, {}, {}, {}
    incoming_su: dict[str, list] = {o.wo_id: [] for o in ops}
    by_lot: dict[str, list[Op]] = {}
    for o in ops:
        by_lot.setdefault(o.lot_id, []).append(o)
        start[o.wo_id] = md.NewIntVar(0, horizon, f"s_{o.wo_id}")
        end[o.wo_id] = md.NewIntVar(0, top, f"e_{o.wo_id}")
        has_su[o.wo_id] = md.NewBoolVar(f"su_{o.wo_id}")
        md.Add(end[o.wo_id] == start[o.wo_id] + int(math.ceil(o.work)) + su * has_su[o.wo_id])
        if o.ready is not None:
            md.Add(start[o.wo_id] >= int(math.ceil(o.ready)))
        lits = []
        for m in o.machines:
            pres[o.wo_id, m] = md.NewBoolVar(f"x_{o.wo_id}_{m}")
            lits.append(pres[o.wo_id, m])
        md.AddExactlyOne(lits)
    for los in by_lot.values():
        los.sort(key=lambda o: o.seq)
        for a, b in zip(los, los[1:]):
            md.Add(start[b.wo_id] >= end[a.wo_id])
    for m in sorted({m for o in ops for m in o.machines}):
        mops = [o for o in ops if m in o.machines]
        arcs = [(0, 0, md.NewBoolVar(f"empty_{m}"))]
        f0 = int(math.ceil(free.get(m, 0.0)))
        for i, o in enumerate(mops, 1):
            arcs.append((i, i, pres[o.wo_id, m].Not()))
            lit = md.NewBoolVar("")
            arcs.append((0, i, lit))
            md.Add(start[o.wo_id] >= f0).OnlyEnforceIf(lit)
            if product.get(m) != o.product:
                incoming_su[o.wo_id].append(lit)
            arcs.append((i, 0, md.NewBoolVar("")))
            for j, p in enumerate(mops, 1):
                if i == j:
                    continue
                lit = md.NewBoolVar("")
                arcs.append((i, j, lit))
                md.Add(start[p.wo_id] >= end[o.wo_id]).OnlyEnforceIf(lit)
                if o.product != p.product:
                    incoming_su[p.wo_id].append(lit)
        md.AddCircuit(arcs)
    for o in ops:   # 들어오는 호(바로 앞 작업) 중 제품이 다른 것이 골라졌으면 셋업
        md.Add(has_su[o.wo_id] == sum(incoming_su[o.wo_id]))
    tardy, comp = [], []
    for o in ops:
        if o.last:
            t = md.NewIntVar(0, late_top, f"t_{o.wo_id}")
            md.Add(t >= end[o.wo_id] - int(math.floor(o.due)))
            tardy.append(t)
            comp.append(end[o.wo_id])
    wt, ws, wc = (int(round(weights[k] * SCALE)) for k in ("tardiness", "setup", "completion"))
    md.Minimize(wt * sum(tardy) + ws * su * sum(has_su.values()) + wc * sum(comp))
    for o in ops:   # 힌트: EDD 답
        m, s, e, h = hint[o.wo_id]
        md.AddHint(start[o.wo_id], int(math.ceil(s)))
        md.AddHint(has_su[o.wo_id], bool(h))
        for mm in o.machines:
            md.AddHint(pres[o.wo_id, mm], mm == m)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = int(params.get("seed", 0))
    solver.parameters.max_deterministic_time = float(params.get("max_deterministic_time", 2.0))
    st = solver.Solve(md)
    name = solver.StatusName(st).lower()
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, name
    out = {}
    for o in ops:
        m = next(mm for mm in o.machines if solver.Value(pres[o.wo_id, mm]))
        h = bool(solver.Value(has_su[o.wo_id]))
        s0 = solver.Value(start[o.wo_id])
        out[o.wo_id] = (m, float(s0), s0 + o.work + (su if h else 0), h)
    return out, name
