"""스케줄러(5일차) 시험: DB 없이 작은 예제로."""
from backend.mes import Planner
from backend.scheduler import Op, solve
from simulator import config

CFG = config.load()
PLAN = Planner(CFG)


def _ops(n_lots=6):
    ops = []
    for i in range(n_lots):
        product = "ABC"[i % 3]
        lot = f"LOT{i}"
        for seq, proc in enumerate(CFG.processes, 1):
            ops.append(Op(f"{lot}-{seq}", lot, seq, product, tuple(PLAN.by_process[proc]),
                          30 * CFG.std_time(product, proc), 1440 + 600 * i, 0.0 if seq == 1 else None,
                          seq == len(CFG.processes)))
    return ops


def _solve(method, ops):
    free = {m.id: 0.0 for m in CFG.machines}
    return solve(method, ops, 0.0, PLAN.cal, free, dict.fromkeys(free), PLAN.setup_est, CFG.raw["scheduling"])


def test_cpsat_is_no_worse_than_edd_and_plan_is_valid():
    ops = _ops()
    edd, cp = _solve("edd", ops), _solve("cpsat", ops)
    assert cp.objective <= edd.objective + 1e-6
    assert cp.setup_min <= edd.setup_min
    for res in (edd, cp):
        assert set(res.slots) == {o.wo_id for o in ops}
        # 한 설비에서 겹치지 않는다
        by_m = {}
        for wid, s in res.slots.items():
            by_m.setdefault(s.machine, []).append((s.start, s.end))
        for spans in by_m.values():
            spans.sort()
            assert all(a[1] <= b[0] + 1e-6 for a, b in zip(spans, spans[1:]))
        # 같은 LOT은 공정 순서대로, 맡을 수 있는 설비에만
        for o in ops:
            assert res.slots[o.wo_id].machine in o.machines
            if o.seq > 1:
                assert res.slots[f"{o.lot_id}-{o.seq - 1}"].end <= res.slots[o.wo_id].start + 1e-6


def test_cpsat_same_input_same_plan():
    ops = _ops(8)
    a, b = _solve("cpsat", ops), _solve("cpsat", ops)
    assert {k: (v.machine, v.start) for k, v in a.slots.items()} == {k: (v.machine, v.start) for k, v in b.slots.items()}


def test_overdue_lots_do_not_make_model_infeasible():
    """납기가 이미 한참 지난 LOT(고장이 길었을 때)도 풀린다."""
    ops = [o.__class__(**{**o.__dict__, "due": -5000.0}) for o in _ops(4)]
    res = _solve("cpsat", ops)
    assert res.status in ("optimal", "feasible") and res.tardy_min > 0
