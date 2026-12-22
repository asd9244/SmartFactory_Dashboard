"""대시보드 개선 1: 주문량·납기 점검(docs/eval/대시보드개선-1-주문량.md).

과거 데이터 생성과 같은 방식(메모리, EDD 배정, 사후보전, 고장 켬)으로 DAYS일을 돌려 잰다.
- 연마 바쁨 = 근무 시간(인수인계 뺀 시간) 중 IDLE(할 일 없음)이 아닌 비율. 목표 85~90%
- 연마 가공 = 24시간 중 RUN 비율(3일차 측정과 같은 정의)
- 진행 중 주문·LOT = 매 정시에 들어왔지만 아직 출하 안 한 주문 수, 검사를 다 안 마친 LOT 수의 평균
- 납기 준수율, 늦은 주문, 하루 출하 수량
처음 WARM일은 빈 공장에서 시작하는 구간이라 뺀다.
사용: Dashboard 폴더에서 uv run python scripts/improve1_order_load.py [일수] [시드...]
환경 변수 ORDERS='{"per_day": [6, 9], "qty": [10, 40]}'로 orders 값을 바꿔 비교할 수 있다.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta

from backend.history import history_config, simulate
from simulator import config

WARM = 7


class States:
    def __init__(self):
        self.ch = defaultdict(list)

    def sensor(self, r):
        pass

    def truth(self, t):
        pass

    def event(self, e):
        if e.type == "state":
            self.ch[e.machine].append((e.t, e.data["state"]))

    def minutes(self, machine: str, start: float, end: float) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        ch = self.ch[machine]
        for (t, s), nxt in zip(ch, ch[1:] + [(end, None)]):
            a, b = max(t, start), min(nxt[0], end)
            if b > a:
                out[s] += b - a
        return out


def one(args):
    seed, days, override = args
    raw = config.load().raw
    cfg = history_config(config.parse({**raw, "seed": seed, "orders": {**raw["orders"], **override}}))
    t0 = time.time()
    col = States()
    run = simulate(cfg, days, sinks=[col])
    start, end = WARM * 1440, days * 1440
    m = col.minutes("G-01", start, end)
    span = end - start
    work = span - m.get("HANDOVER", 0) - m.get("OFF", 0)
    s_ts, e_ts = cfg.factory_time(start), cfg.factory_time(end)
    orders = [o for o in run.repo.orders.values() if o["created_ts"] >= s_ts]
    shipped = [o for o in orders if o["shipped_ts"] and o["shipped_ts"] <= e_ts]
    late = [o for o in shipped if o["shipped_ts"] > o["due_ts"]]
    hours = [s_ts + timedelta(hours=h) for h in range(int(span // 60))]
    open_orders = [sum(1 for o in run.repo.orders.values()
                       if o["created_ts"] <= h and (o["shipped_ts"] is None or o["shipped_ts"] > h)) for h in hours]
    return {"seed": seed, "busy": 1 - m.get("IDLE", 0) / work, "run": m.get("RUN", 0) / span,
            "setup": m.get("SETUP", 0) / span, "down": m.get("BREAKDOWN", 0) / span,
            "orders": len(orders), "per_day": sum(o["qty"] for o in orders) / (days - WARM),
            "ontime": 1 - len(late) / max(1, len(shipped)), "late": len(late),
            "unshipped_overdue": sum(1 for o in orders if not o["shipped_ts"] and o["due_ts"] < e_ts),
            "open_avg": sum(open_orders) / len(open_orders), "open_min": min(open_orders),
            "lead_h": sorted((o["shipped_ts"] - o["created_ts"]).total_seconds() / 3600 for o in shipped)[len(shipped) // 2],
            "sec": time.time() - t0}


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    seeds = [int(s) for s in sys.argv[2:]] or [42, 7, 123]
    override = json.loads(os.environ.get("ORDERS", "{}"))
    with ProcessPoolExecutor(max(1, min(len(seeds), (os.cpu_count() or 2) - 1))) as ex:
        res = list(ex.map(one, [(s, days, override) for s in seeds]))
    print(f"{days}일(앞 {WARM}일 뺌), 시드 {seeds}, 바꾼 값 {override or '없음'}\n")
    print("| 시드 | 주문 | 하루 수량 | 연마 바쁨 | 연마 가공 | 셋업 | 고장 | 진행 중 주문(평균/최소) | 주문~출하 중앙(h) | 납기 준수율 | 늦은 주문 | 납기 지난 미출하 | 초 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in res:
        print(f"| {r['seed']} | {r['orders']} | {r['per_day']:.0f} | {r['busy']:.0%} | {r['run']:.0%} | {r['setup']:.0%} | "
              f"{r['down']:.1%} | {r['open_avg']:.1f} / {r['open_min']} | {r['lead_h']:.0f} | {r['ontime']:.1%} | "
              f"{r['late']} | {r['unshipped_overdue']} | {r['sec']:.0f} |")


if __name__ == "__main__":
    main()
