"""3일차 주문·납기 점검(docs/eval/3일차-주문-납기-여유.md).

고장 없이(돌발·베어링·냉각 끔) ERP 주문 + 지금 배정 규칙으로 DAYS일을 돌려,
납기 여유(납기 - 마지막 검사 완료)가 얼마나 되는지와 자재가 모자란 날을 센다.
사용: Dashboard 폴더에서 uv run python scripts/day3_order_slack.py [일수] [시드...]
"""
import statistics as st
import sys
from collections import defaultdict

from backend import erp
from backend.mes import MachineLoad, Planner
from simulator import config
from simulator.core import Factory, ListSink, WorkOrder

DAY = 1440


def run(cfg, days):
    sink = ListSink()
    f = Factory(cfg, sink)
    planner = Planner(cfg)
    loads: dict[str, MachineLoad] = {}
    orders, lot_order = {}, {}
    for day in range(days):
        release, os_ = erp.orders_for_day(cfg, day)
        f.run_until(cfg.minutes_of(release))
        for o in os_:
            orders[o.order_id] = o
            for lot in erp.lots_for(cfg, o.order_id, o.product, o.qty, release):   # 여유 수량 없이(납기 여유만 본다)
                lot_order[lot.lot_id] = o.order_id
                for w in planner.plan_lot(lot, release, loads):
                    f.submit(WorkOrder(w.wo_id, w.lot_id, w.seq, w.process, w.machine_id, w.product, w.qty))
    f.run_until((days + 7) * DAY)
    done_t, inspected = defaultdict(float), defaultdict(int)
    run_min = defaultdict(float)
    for e in sink.events:
        if e.type == "part_done" and "pass" in e.data:
            oid = lot_order[e.data["lot_id"]]
            done_t[oid] = max(done_t[oid], e.t)
            inspected[oid] += 1
        if e.type == "part_done" and e.t < days * DAY:
            run_min[e.machine] += e.data["cycle_min"]
    measured = [o for o in orders.values() if cfg.minutes_of(o.created_ts) < (days - 7) * DAY]
    margin = [(cfg.minutes_of(o.due_ts) - done_t[o.order_id]) / 60 for o in measured if inspected[o.order_id] == o.qty]
    print(f"== 시드 {cfg.seed}, {days}일, 주문 {len(measured)}건, 하루 평균 {sum(o.qty for o in measured) / (days - 7):.0f}개")
    print("  설비 가공 비율:", {m: f"{run_min[m] / (days * DAY):.0%}" for m in sorted(run_min)})
    print(f"  납기 여유 중앙 {st.median(margin):.0f}h, 최소 {min(margin):.0f}h, 고장 없이 납기 준수율 "
          f"{sum(m >= 0 for m in margin) / len(margin):.0%}")
    print("  여유 6/12/24시간 미만:", " / ".join(f"{sum(0 <= m < h for m in margin) / len(margin):.0%}" for h in (6, 12, 24)))
    for name, m in cfg.raw["materials"].items():
        prods = [p for p, v in cfg.products.items() if v["material"] == name]
        stock, pipeline, short = m["initial"], [], 0
        for day in range(days):
            stock += sum(q for d, q in pipeline if d == day)
            pipeline = [(d, q) for d, q in pipeline if d > day]
            need = sum(o.qty for o in erp.orders_for_day(cfg, day)[1] if o.product in prods)
            short += need > stock
            stock = max(0, stock - need)
            while stock + sum(q for _, q in pipeline) < m["reorder_point"]:
                pipeline.append((day + m["lead_days"], m["order_qty"]))
        print(f"  자재 {name}: 모자란 날 {short}/{days}")


if __name__ == "__main__":
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    seeds = [int(s) for s in sys.argv[2:]] or [42, 7, 123]
    base = config.load()
    for seed in seeds:
        run(config.parse({**base.raw, "seed": seed, "faults": None}), days)
