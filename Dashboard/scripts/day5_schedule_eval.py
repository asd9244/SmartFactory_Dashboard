"""5일차 스케줄링 평가(docs/eval/5일차-스케줄링.md).

같은 시드(같은 주문, 같은 고장)로 배정 방식만 바꿔 DAYS일씩 돌린다(메모리, 사후보전, 고장 켬).
- fifo: 4일차까지 방식. LOT을 만든 순서대로 가장 먼저 비는 설비에 붙이고 바로 다 보낸다
- edd: 납기 빠른 LOT부터(비교 기준). 다시 계획할 때마다 같은 규칙
- cpsat: OR-Tools CP-SAT(목표 = 지연 x 10 + 셋업 x 1 + 완료 시각 x 0.01)
재는 것: 납기 준수율(출하 주문 중 납기 안), 지연 시간 합, 셋업 시간 합(설비 SETUP 상태), 출하 수량, 재스케줄 횟수
사용: Dashboard 폴더에서 uv run python scripts/day5_schedule_eval.py [일수] [시드...]
"""
from __future__ import annotations

import os
import statistics as stats
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from backend.history import simulate
from simulator import config

METHODS = os.environ.get("METHODS", "fifo,edd,cpsat").split(",")   # cpsat@12 = 안전 여유 12시간


class Setups:
    def __init__(self):
        self.ch = defaultdict(list)

    def sensor(self, r):
        pass

    def truth(self, t):
        pass

    def event(self, e):
        if e.type == "state":
            self.ch[e.machine].append((e.t, e.data["state"]))

    def minutes(self, state: str, end: float) -> float:
        tot = 0.0
        for ch in self.ch.values():
            for (t, s), nxt in zip(ch, ch[1:] + [(end, None)]):
                if s == state:
                    tot += min(nxt[0], end) - t
        return tot


def one(args):
    seed, method, days = args
    raw = config.load().raw
    name, _, margin = method.partition("@")
    sched = {**raw["scheduling"], "method": name}
    if margin:
        sched["due_margin_hours"] = float(margin)
    cfg = config.parse({**raw, "seed": seed, "scheduling": sched})
    t0 = time.time()
    col = Setups()
    run = simulate(cfg, days, sinks=[col])
    orders = list(run.repo.orders.values())
    shipped = [o for o in orders if o["shipped_ts"]]
    late = [max(0.0, (o["shipped_ts"] - o["due_ts"]).total_seconds() / 3600) for o in shipped]
    end_ts = cfg.factory_time(days * 1440)
    overdue_open = sum(1 for o in orders if not o["shipped_ts"] and o["due_ts"] < end_ts)
    return {"seed": seed, "method": method, "orders": len(orders), "shipped": len(shipped),
            "ontime": sum(x == 0 for x in late) / len(shipped), "late_h": sum(late), "late_n": sum(x > 0 for x in late),
            "overdue_open": overdue_open, "qty": sum(o["qty"] for o in shipped),
            "setup_h": col.minutes("SETUP", days * 1440) / 60, "runs": len(run.repo.runs),
            "status": {s: sum(r["status"] == s for r in run.repo.runs) for s in {r["status"] for r in run.repo.runs}},
            "sec": time.time() - t0}


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    seeds = [int(s) for s in sys.argv[2:]] or [1001, 1002, 1003]
    jobs = [(s, m, days) for s in seeds for m in METHODS]
    with ProcessPoolExecutor(max(1, min(len(jobs), (os.cpu_count() or 2) - 1))) as ex:
        res = list(ex.map(one, jobs))
    print(f"{days}일, 시드 {seeds}\n")
    print("| 시드 | 방식 | 출하 주문 | 납기 준수율 | 늦은 주문 | 지연 합(h) | 납기 지났는데 미출하 | 셋업 합(h) | 출하 수량 | 재스케줄 | CP-SAT 결과 | 걸린 초 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in res:
        print(f"| {r['seed']} | {r['method']} | {r['shipped']}/{r['orders']} | {r['ontime']:.1%} | {r['late_n']} | "
              f"{r['late_h']:.1f} | {r['overdue_open']} | {r['setup_h']:.1f} | {r['qty']:,} | {r['runs']} | {r['status']} | {r['sec']:.0f} |")
    print("\n| 방식 | 납기 준수율(평균) | 지연 합 h(평균) | 셋업 합 h(평균) | 출하 수량(평균) |")
    print("|---|---|---|---|---|")
    for m in METHODS:
        rs = [r for r in res if r["method"] == m]
        print(f"| {m} | {stats.mean(r['ontime'] for r in rs):.1%} | {stats.mean(r['late_h'] for r in rs):.1f} | "
              f"{stats.mean(r['setup_h'] for r in rs):.1f} | {stats.mean(r['qty'] for r in rs):,.0f} |")


if __name__ == "__main__":
    main()
