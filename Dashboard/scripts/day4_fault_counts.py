"""4일차 계획용 측정: 과거 데이터 기간을 정하려고, 사후보전(고장 나면 고침)으로 DAYS일을 돌려
고장 원인별 건수, 베어링 고장 30건이 모이는 날, 하루 데이터 양, 실행 시간을 잰다.

ERP 주문 + 지금 배정 규칙(3일차 점검 스크립트와 같은 단순 구동: 자재·보충 LOT 없음, 고장 설비 회피 없음).
DB·MQTT를 쓰지 않는다. sim_truth는 보지 않고 machine_event(고장 이벤트)만 센다.
사용: Dashboard 폴더에서 uv run python scripts/day4_fault_counts.py [일수] [시드...]
"""
import sys
import time
from collections import Counter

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
    t0 = time.perf_counter()
    for day in range(days):
        release, os_ = erp.orders_for_day(cfg, day)
        f.run_until(cfg.minutes_of(release))
        for o in os_:
            for lot in erp.lots_for(cfg, o.order_id, o.product, o.qty, release):
                for w in planner.plan_lot(lot, release, loads):
                    f.submit(WorkOrder(w.wo_id, w.lot_id, w.seq, w.process, w.machine_id, w.product, w.qty))
    f.run_until(days * DAY)
    elapsed = time.perf_counter() - t0
    brk = [(e.t, e.machine, e.data["cause"]) for e in sink.events if e.type == "breakdown"]
    bearing_days = sorted(t / DAY for t, _, c in brk if c == "bearing")
    reach30 = bearing_days[29] if len(bearing_days) >= 30 else None
    marks = [d for d in (120, 150, 180, 210, 240, 270) if d <= days]
    print(f"== 시드 {cfg.seed}, {days}일, 실행 {elapsed:.0f}초 (하루 {elapsed / days * 1000:.0f}ms)")
    print(f"  베어링 30건째: {reach30:.0f}일째" if reach30 else f"  베어링 30건 못 채움({len(bearing_days)}건)")
    for d in marks:
        c = Counter(cause for t, _, cause in brk if t < d * DAY)
        print(f"  {d}일까지: 베어링 {c['bearing']}, 냉각 {c['cooling']}, 돌발 {c['random']}")
    print(f"  하루 평균: 센서 {len(sink.sensors) / days:,.0f}건, 이벤트 {len(sink.events) / days:,.0f}건")
    return reach30


if __name__ == "__main__":
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 270
    seeds = [int(s) for s in sys.argv[2:]] or [42, 7, 123, 1001, 1002, 1003]
    base = config.load()
    got = [run(config.parse({**base.raw, "seed": s, "scheduling": {"method": "fifo"}}), days) for s in seeds]
    ok = [g for g in got if g]
    print(f"베어링 30건째 날: 최소 {min(ok):.0f}, 최대 {max(ok):.0f}일 (시드 {len(ok)}/{len(seeds)}개 채움)")
