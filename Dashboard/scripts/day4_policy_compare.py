"""4일차 보전 정책 비교(docs/eval/4일차-보전-정책-비교.md).

사후보전 / 예방보전(베어링 가공 N시간마다 교체, N을 바꿔 가며) / 예지보전(모델 경고 -> 보전)을
같은 시드(같은 주문, 같은 베어링 수명)로 DAYS일씩 돌려 비교한다. 예지보전 모델은 시드 42 사후보전 데이터로 학습한다
(과거 데이터와 같은 데이터, 평가 시드와 겹치지 않음).

재는 것
- 정지 시간: 고장 정지(BREAKDOWN) + 계획 보전(MAINT), 시간
- OEE: 설비 5대(검사기 제외) 평균, 연마기 G-01. 계획 보전은 계획 정지라 가동률을 깎지 않는다(결정 0006)
- 납기 준수율: 출하한 주문 중 납기 안에 출하한 비율
- 보전 비용: config maintenance_cost. 고장 수리 = 인건비 x 수리 시간 + 부품 + 2차 손상, 계획 보전 = 인건비 x 보전 시간 + 부품
- 버린 수명: 계획 보전 때 남아 있던 실제 수명(정답 표, 채점에만 씀)
사용: Dashboard 폴더에서 uv run python scripts/day4_policy_compare.py [일수] [작업 프로세스 수]
"""
from __future__ import annotations

import os
import pickle
import statistics as stats
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from backend.history import simulate
from backend.oee import compute as oee_compute
from backend.policy import PredictivePolicy, PreventivePolicy
from ml.features import HourlyBuilder
from ml.model import PdmModel
from simulator import config

SEEDS = [1001, 1002, 1003]
TRAIN_SEED = 42
PM_HOURS = list(range(60, 150, 10))


class Collect:
    """비교에 필요한 이벤트와 정답(버린 수명)만 모은다."""

    def __init__(self):
        self.events, self.truths = [], []

    def sensor(self, r):
        pass

    def event(self, e):
        if e.type in ("state", "part_done", "breakdown", "repaired", "maintenance", "maintained"):
            self.events.append(e)

    def truth(self, t):
        if t.kind == "maintenance":
            self.truths.append(t)


def metrics(cfg, run, col: Collect, days: float) -> dict:
    end = days * 1440
    proc = {m.id: m.process for m in cfg.machines}
    states = defaultdict(list)
    for e in col.events:
        if e.type == "state":
            states[e.machine].append((e.t, e.data["state"]))
    minutes = {}
    for m, ch in states.items():
        d = defaultdict(float)
        for (t, s), nxt in zip(ch, ch[1:] + [(end, None)]):
            d[s] += min(nxt[0], end) - t
        minutes[m] = d
    insp = {}
    std, produced = defaultdict(float), defaultdict(int)
    for e in col.events:
        if e.type == "part_done":
            produced[e.machine] += 1
            std[e.machine] += cfg.std_time(e.data["product"], proc[e.machine])
            if "pass" in e.data:
                insp[(e.data["lot_id"], e.data["piece"])] = e.data["pass"]
    inspected, good = defaultdict(int), defaultdict(int)
    for e in col.events:
        if e.type == "part_done" and "pass" not in e.data:
            k = (e.data["lot_id"], e.data["piece"])
            if k in insp:
                inspected[e.machine] += 1
                good[e.machine] += insp[k]
    oee = {m: oee_compute(minutes[m], std[m], produced[m], inspected[m], good[m])
           for m in minutes if proc[m] != cfg.processes[-1]}
    cost_cfg = cfg.raw["maintenance_cost"]
    cost = defaultdict(float)
    counts = defaultdict(int)
    for e in col.events:
        if e.type == "repaired":
            c = e.data["cause"]
            counts[f"고장_{c}"] += 1
            cost[f"고장_{c}"] += (cost_cfg["labor_hourly"] * e.data["repair_min"] / 60 + cost_cfg["parts"].get(c, 0)
                                + cost_cfg.get("breakdown_extra", {}).get(c, 0))
        elif e.type == "maintained":
            k = e.data["kind"]
            counts[f"보전_{k}"] += 1
            cost[f"보전_{k}"] += cost_cfg["labor_hourly"] * e.data["maint_min"] / 60 + cost_cfg["parts"].get(k, 0)
    orders = [o for o in run.repo.orders.values() if o["shipped_ts"]]
    on_time = sum(o["shipped_ts"] <= o["due_ts"] for o in orders) / len(orders)
    wasted = [t.data["remaining_hours"] for t in col.truths if t.data["remaining_hours"] is not None]
    return {
        "down_bk_h": sum(d.get("BREAKDOWN", 0) for d in minutes.values()) / 60,
        "down_pm_h": sum(d.get("MAINT", 0) for d in minutes.values()) / 60,
        "oee_avg": stats.mean(o.oee for o in oee.values() if o.oee is not None),
        "oee_g01": oee["G-01"].oee,
        "avail_avg": stats.mean(o.availability for o in oee.values() if o.availability is not None),
        "on_time": on_time,
        "shipped": len(orders),
        "good": sum(insp.values()),
        "cost": sum(cost.values()),
        "cost_by": dict(cost),
        "counts": dict(counts),
        "wasted_med": stats.median(wasted) if wasted else None,
    }


def run_one(args):
    seed, days, policy_name, param, model_path = args
    cfg = config.parse({**config.load().raw, "seed": seed, "scheduling": {"method": "fifo"}})
    col = Collect()
    policy, sinks = None, [col]
    if policy_name == "예방":
        policy = PreventivePolicy(cfg, *param)
        sinks.append(policy)
    elif policy_name == "예지":
        with open(model_path, "rb") as f:
            policy = PredictivePolicy(cfg, pickle.load(f))
        sinks.append(policy)
    t0 = time.perf_counter()
    run = simulate(cfg, days, sinks=sinks, policy=policy)
    m = metrics(cfg, run, col, days)
    m["sec"] = time.perf_counter() - t0
    return seed, policy_name, param, m


def train(days):
    cfg = config.parse({**config.load().raw, "seed": TRAIN_SEED, "scheduling": {"method": "fifo"}})
    b = HourlyBuilder.for_config(cfg)
    simulate(cfg, days, sinks=[b])
    b.flush()
    return PdmModel.train(b.rows, b.marks, {m.id: m.process for m in cfg.machines}, cfg.raw.get("pdm"))


def summarize(results, key):
    rows = [m for s, p, prm, m in results if (p, prm) == key]
    def avg(k):
        return stats.mean(r[k] for r in rows)
    counts = defaultdict(float)
    for r in rows:
        for k, v in r["counts"].items():
            counts[k] += v / len(rows)
    wasted = [r["wasted_med"] for r in rows if r["wasted_med"] is not None]
    return {"down_bk_h": avg("down_bk_h"), "down_pm_h": avg("down_pm_h"), "oee_avg": avg("oee_avg"),
            "oee_g01": avg("oee_g01"), "on_time": avg("on_time"), "good": avg("good"), "cost": avg("cost"),
            "counts": dict(counts), "wasted": stats.mean(wasted) if wasted else None,
            "on_time_each": [round(r["on_time"] * 100, 1) for r in rows]}


def line(name, s):
    c = s["counts"]
    w = f"{s['wasted']:.0f}h" if s["wasted"] is not None else "—"
    return (f"| {name} | {s['down_bk_h']:.0f} | {s['down_pm_h']:.0f} | {s['down_bk_h'] + s['down_pm_h']:.0f} | "
            f"{s['oee_avg']:.1%} | {s['oee_g01']:.1%} | {s['on_time']:.1%} | {s['good']:,.0f} | "
            f"{s['cost'] / 1e6:.1f} | 베어링 고장 {c.get('고장_bearing', 0):.1f}, 냉각 고장 {c.get('고장_cooling', 0):.1f}, "
            f"돌발 {c.get('고장_random', 0):.1f}, 베어링 교체 {c.get('보전_bearing', 0):.1f}, 냉각 정비 {c.get('보전_cooling', 0):.1f} | {w} |")


HEADER = ("| 정책 | 고장 정지 h | 계획 보전 h | 정지 합 h | OEE 평균 | OEE G-01 | 납기 준수율 | 양품 | 보전 비용(백만원) "
          "| 건수(시드 평균) | 버린 수명(중앙) |\n|---|---|---|---|---|---|---|---|---|---|---|")


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 240
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else max(1, (os.cpu_count() or 2) - 1)
    t0 = time.perf_counter()
    model = train(days)
    path = os.path.join(tempfile.gettempdir(), f"pdm_model_{os.getpid()}.pkl")
    with open(path, "wb") as f:
        pickle.dump(model, f)
    print(f"모델 학습 {time.perf_counter() - t0:.0f}초, 작업 프로세스 {workers}개")
    jobs = [(s, days, "사후", None, path) for s in SEEDS] + [(s, days, "예지", None, path) for s in SEEDS]
    jobs += [(s, days, "예방", (n, None), path) for s in SEEDS for n in PM_HOURS]
    with ProcessPoolExecutor(workers) as ex:
        results = list(ex.map(run_one, jobs))
        pm = {n: summarize(results, ("예방", (n, None))) for n in PM_HOURS}
        best = min(PM_HOURS, key=lambda n: pm[n]["cost"])
        jobs2 = [(s, days, "예방", (best, ch), path) for s in SEEDS for ch in (24, 48)]
        results += list(ex.map(run_one, jobs2))
    print(f"\n전체 {time.perf_counter() - t0:.0f}초\n")
    print("### 예방보전 주기 훑기 (베어링 가공 N시간마다 교체, 시드 3개 평균)\n")
    print("| N | 보전 비용(백만원) | 정지 합 h | 베어링 고장 | 납기 준수율 |\n|---|---|---|---|---|")
    for n in PM_HOURS:
        s = pm[n]
        print(f"| {n} | {s['cost'] / 1e6:.1f} | {s['down_bk_h'] + s['down_pm_h']:.0f} | "
              f"{s['counts'].get('고장_bearing', 0):.1f} | {s['on_time']:.1%} |")
    print(f"\n비용이 가장 적은 N = {best}\n")
    print("### 정책 비교 (시드 3개 평균)\n")
    print(HEADER)
    print(line("사후보전", summarize(results, ("사후", None))))
    print(line(f"예방보전 (베어링 {best}h)", pm[best]))
    for ch in (24, 48):
        print(line(f"예방보전 (베어링 {best}h + 냉각 {ch}h마다 정비)", summarize(results, ("예방", (best, ch)))))
    print(line("예지보전", summarize(results, ("예지", None))))
    print("\n시드별 납기 준수율(%):")
    for key, name in ((("사후", None), "사후"), (("예방", (best, None)), "예방"), (("예지", None), "예지")):
        print(f"  {name}: {summarize(results, key)['on_time_each']}")
    os.remove(path)


if __name__ == "__main__":
    main()
