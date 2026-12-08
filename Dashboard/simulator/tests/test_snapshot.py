"""디지털 트윈용 상태 요약과 되살리기(결정 0025)."""
import json

from simulator import config
from simulator.core import BREAKDOWN, Factory, FaultCommand, ListSink

from test_core import CFG, DAILY, DAY, route


def _factory_at(t: float, wos, faults=()) -> Factory:
    f = Factory(CFG, ListSink())
    for wo in wos:
        f.submit(wo)
    for at, cmd in faults:
        f.run_until(at)
        f.inject(cmd)
    f.run_until(t)
    return f


def _restore(snap: dict, cfg=CFG) -> tuple[Factory, ListSink]:
    sink = ListSink()
    return Factory.from_snapshot(cfg, sink, json.loads(json.dumps(snap)), seed=7), sink


def test_snapshot_is_json_and_keeps_time_and_unfinished_lots():
    f = _factory_at(600, DAILY)
    snap = f.snapshot()
    json.dumps(snap, allow_nan=False)   # 무한대 없이 JSON으로
    assert snap["t"] == 600
    done = {lt.lot_id for lt in f.lots.values() if lt.steps_done == len(CFG.processes)}
    assert {d["lot_id"] for d in snap["lots"]} == set(f.lots) - done


def test_restored_factory_finishes_every_work_order_once():
    f = _factory_at(600, DAILY)
    snap = f.snapshot()
    left = {w["wo_id"] for m in snap["machines"].values() for w in m["queue"] + ([m["current"]] if m["current"] else [])}
    assert left   # 아직 할 일이 있는 시점에서 자른다
    g, sink = _restore(snap)
    assert g.now == 600
    g.run_until(600 + 5 * DAY)
    done = [e.data["wo_id"] for e in sink.events if e.type == "wo_done"]
    assert sorted(done) == sorted(left)


def test_in_progress_work_order_continues_from_done_pieces():
    f = _factory_at(600, DAILY)
    snap = f.snapshot()
    cur = next(m for m in snap["machines"].values() if m["current"] and m["current_done"] > 0)
    wo, n = cur["current"], cur["current_done"]
    g, sink = _restore(snap)
    g.run_until(600 + 5 * DAY)
    parts = [e for e in sink.events if e.type == "part_done" and e.data["wo_id"] == wo["wo_id"]]
    assert len(parts) == wo["qty"] - n
    assert parts[0].data["piece"] == n + 1


def test_breakdown_resumes_with_remaining_repair_time():
    f = _factory_at(600, DAILY, faults=[(550, FaultCommand("c1", "L-01", "breakdown"))])
    snap = f.snapshot()
    down = snap["machines"]["L-01"]["down"]
    assert down and down[0] == "breakdown" and down[2] > 0
    g, sink = _restore(snap)
    g.run_until(600 + DAY)
    first = next(e for e in sink.events if e.machine == "L-01" and e.type == "state")
    assert first.data["state"] == BREAKDOWN and first.t == 600
    rep = next(e for e in sink.events if e.machine == "L-01" and e.type == "repaired")
    assert abs(rep.t - (600 + down[2])) < 1e-6
    assert rep.data["repair_min"] == round(down[3], 2)


def test_wear_and_bearing_are_copied():
    f = _factory_at(2 * DAY, DAILY + route("L4", "A", 60))
    snap = f.snapshot()
    g, _ = _restore(snap)
    for m, d in snap["machines"].items():
        assert g.machines[m].wear == d["wear"]
        assert g.machines[m].bearing_p == d["bearing_p"]


def test_extra_machine_not_in_snapshot_starts_fresh():
    raw = config.load().raw
    cfg2 = config.parse({**raw, "machines": raw["machines"] + [{"id": "G-02", "process": "연마"}]})
    snap = _factory_at(600, DAILY).snapshot()
    g, _ = _restore(snap, cfg2)
    assert "G-02" in g.machines and not g.machines["G-02"].queue


def test_snapshot_does_not_change_live_run():
    """요약을 떠도 실시간 공장의 결과는 그대로다(같은 시드 -> 같은 결과)."""
    a = Factory(CFG, ListSink())
    b = Factory(CFG, ListSink())
    for f in (a, b):
        for wo in DAILY:
            f.submit(wo)
    for t in range(60, 2 * DAY, 60):
        a.run_until(t)
        a.snapshot()
        b.run_until(t)
    assert a.sink.events == b.sink.events
