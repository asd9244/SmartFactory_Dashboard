"""4일차 예지보전 평가(docs/eval/4일차-예지보전.md).

학습: 시드 42를 사후보전으로 DAYS일(과거 데이터와 같은 데이터). 평가: 학습에 안 쓴 시드들, 같은 방식.
모델은 센서 값과 정비 기록(고장·수리 이벤트)만 본다. 정답 표(sim_truth)는 이 스크립트가 채점할 때만 쓴다.

채점 규칙
- 경보 한 번 = 설비별로 "주의"가 꺼져 있다가 켜진 때.
- 맞는 경보: 그때 실제로 고장이 다가오고 있었다.
  베어링 = 정답 표의 수명으로 계산한 남은 가공 시간이 TRUE_WINDOW_H 이하, 냉각 = 냉각 이상이 시작된 뒤(정답 표).
  그 밖의 경보는 잘못된 경보(선반처럼 조짐 고장이 없는 설비의 경보도 포함).
- 잡은 고장: "실제로 고장이 다가오던 시간"(위와 같은 기준)에 주의가 켜져 있었다.
  조기 경보 시간 = 그 시간 중 주의가 처음 켜져 있던 때 ~ 고장(가공 시간, 공장 시간). 그래서 최대 TRUE_WINDOW_H(베어링).
- RUL 오차(MAE): RUL을 낸 시간(이상 점수 >= gate)마다 |예측 - 실제 남은 가공 시간|. 실제 남은 시간 구간별로.
  비교 기준 RUL = 평균 수명 - 교체 뒤 가공 시간(베어링), 주의 근처 평균 남은 시간(냉각).
- 돌발 고장은 따로: 고장 전 24시간 안에 주의가 켜져 있었던 비율(조짐이 없으니 낮은 게 정상).
사용: Dashboard 폴더에서 uv run python scripts/day4_pdm_eval.py [일수] [평가 시드...]
"""
from __future__ import annotations

import statistics as st
import sys
import time
from collections import defaultdict

from backend.history import simulate
from ml.features import HourlyBuilder
from ml.model import PdmModel, score_all
from simulator import config

TRAIN_SEED = 42
TRUE_WINDOW_H = 120


class TruthLog:
    """채점용 정답 표. 모델에는 넘기지 않는다."""

    def __init__(self):
        self.rows = []

    def sensor(self, r):
        pass

    def event(self, e):
        pass

    def truth(self, t):
        self.rows.append(t)


def generate(cfg, days):
    b, truth = HourlyBuilder.for_config(cfg), TruthLog()
    simulate(cfg, days, sinks=[b, truth])
    b.flush()
    return b, truth.rows


def true_remaining(rows, marks, truths):
    """줄마다 (원인, 실제 남은 가공 시간) 또는 None. 정답 표로 계산한다."""
    installs = defaultdict(list)
    for t in truths:
        if t.kind == "bearing_installed":
            installs[t.data["machine"]].append((t.t, t.data["life_hours"]))
    # 냉각 이상 구간: 시작(정답 표) ~ 고장(정비 기록 run_h)
    onsets = defaultdict(list)
    for t in truths:
        if t.kind == "cooling_onset":
            onsets[t.data["machine"]].append(t.t)
    cool_end = defaultdict(list)
    for mk in marks:
        if mk.cause == "cooling" and mk.type in ("breakdown", "maintenance"):
            cool_end[mk.machine].append((mk.t, mk.run_h, mk.type == "breakdown"))
    out = []
    for r in rows:
        val = None
        ins = [x for x in installs.get(r.machine, []) if x[0] <= r.t_start]
        if ins:
            val = ("bearing", ins[-1][1] - r.age_h["bearing"])
        for t0 in onsets.get(r.machine, []):
            end = next((e for e in cool_end[r.machine] if e[0] >= t0), None)
            if t0 <= r.t_end and end and r.t_end <= end[0] and end[2]:
                val = ("cooling", end[1] - r.run_h)
        out.append(val)
    return out


def evaluate(model, b, truths, label):
    rows, marks = b.rows, b.marks
    scores = score_all(model, rows)
    truth = true_remaining(rows, marks, truths)
    res = {"label": label}
    for method in ("model", "baseline"):
        prev, episodes = defaultdict(bool), []
        for r, s, tv in zip(rows, scores, truth):
            on = s.alarm if method == "model" else s.baseline_alarm
            if on and not prev[r.machine]:
                ok = tv is not None and (tv[0] == "cooling" or tv[1] <= TRUE_WINDOW_H)
                episodes.append((r, ok, tv))
            prev[r.machine] = on
        caught, missed, leads, cal = defaultdict(int), defaultdict(int), defaultdict(list), defaultdict(list)
        for cause in ("bearing", "cooling"):
            for mk in (m for m in marks if m.type == "breakdown" and m.cause == cause):
                start = max([m.run_h for m in marks if m.machine == mk.machine and m.cause == cause
                             and m.type in ("repaired", "maintained") and m.run_h < mk.run_h] or [0.0])
                # 고장 전 "실제로 고장이 다가오던 시간"에 주의가 켜져 있었나(그 전부터 켜져 있었어도 된다)
                hits = [r for r, s, tv in zip(rows, scores, truth)
                        if r.machine == mk.machine and start < r.run_h <= mk.run_h and tv and tv[0] == cause
                        and (cause == "cooling" or tv[1] <= TRUE_WINDOW_H)
                        and (s.alarm if method == "model" else s.baseline_alarm)]
                if hits:
                    caught[cause] += 1
                    leads[cause].append(mk.run_h - hits[0].run_h)
                    cal[cause].append((mk.t - hits[0].t_end) / 60)
                else:
                    missed[cause] += 1
        false_eps = [r for r, ok, tv in episodes if not ok]
        res[method] = {"caught": dict(caught), "missed": dict(missed), "leads": dict(leads), "cal": dict(cal),
                       "false": len(false_eps), "false_by_machine": _count(r.machine for r in false_eps),
                       "episodes": len(episodes)}
    # 경고(RUL <= warn) 첫 시각 ~ 고장
    warn_leads = defaultdict(list)
    for cause in ("bearing", "cooling"):
        for mk in (m for m in marks if m.type == "breakdown" and m.cause == cause):
            start = max([m.run_h for m in marks if m.machine == mk.machine and m.cause == cause
                         and m.type in ("repaired", "maintained") and m.run_h < mk.run_h] or [0.0])
            w = [r for r, s in zip(rows, scores) if r.machine == mk.machine and s.level == 2
                 and start < r.run_h <= mk.run_h]
            warn_leads[cause].append(mk.run_h - w[0].run_h if w else None)
    res["warn_leads"] = dict(warn_leads)
    # RUL 오차
    errs = defaultdict(lambda: defaultdict(list))
    for r, s, tv in zip(rows, scores, truth):
        if s.rul_run_h is None or tv is None or tv[0] != s.cause:
            continue
        actual = tv[1]
        bucket = "0-24" if actual <= 24 else "24-48" if actual <= 48 else "48-100" if actual <= 100 else None
        if bucket is None:
            continue
        base = (max(0.0, model.mean_life[s.cause] - r.age_h["bearing"]) if s.cause == "bearing"
                else model.mean_rul_gated[s.cause])
        errs[s.cause][bucket].append((abs(s.rul_run_h - actual), abs(base - actual)))
    res["rul"] = {c: {k: (st.mean(e for e, _ in v), st.mean(b for _, b in v), len(v)) for k, v in d.items()}
                  for c, d in errs.items()}
    # 돌발 고장
    rnd = [m for m in marks if m.type == "breakdown" and m.cause == "random"]
    flagged = 0
    for mk in rnd:
        flagged += any(s.alarm for r, s in zip(rows, scores) if r.machine == mk.machine and mk.t - 1440 <= r.t_end <= mk.t)
    res["random"] = (len(rnd), flagged)
    res["machining_h"] = sum(r.n for r in rows) / 60
    return res


def _count(it):
    d = defaultdict(int)
    for x in it:
        d[x] += 1
    return dict(sorted(d.items()))


def fmt_lead(v):
    return f"중앙 {st.median(v):.0f} / 최소 {min(v):.0f} / 최대 {max(v):.0f}" if v else "—"


def report(res):
    print(f"\n== {res['label']} (가공 {res['machining_h']:,.0f}시간)")
    for method, name in (("model", "모델(보정 잔차)"), ("baseline", "단순 임계값")):
        m = res[method]
        for cause in ("bearing", "cooling"):
            c, ms = m["caught"].get(cause, 0), m["missed"].get(cause, 0)
            print(f"  {name} {cause}: 잡음 {c}/{c + ms}, 조기 경보 가공h {fmt_lead(m['leads'].get(cause, []))}"
                  f", 공장h {fmt_lead(m['cal'].get(cause, []))}")
        print(f"  {name} 잘못된 경보 {m['false']}건 {m['false_by_machine']} (경보 {m['episodes']}번 중)")
    for cause, v in res["warn_leads"].items():
        got = [x for x in v if x is not None]
        print(f"  경고(RUL<=24h) {cause}: {len(got)}/{len(v)}건 고장 전 경고, 경고~고장 가공h {fmt_lead(got)}")
    for cause, d in res["rul"].items():
        print(f"  RUL MAE {cause}: " + ", ".join(f"실제 {k}h: 모델 {a:.1f} / 기준 {b:.1f} ({n}시간)"
                                                for k, (a, b, n) in sorted(d.items(), key=lambda x: float(x[0].split('-')[0]))))
    n, f = res["random"]
    print(f"  돌발 고장 {n}건 중 직전 24시간에 주의 {f}건")


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 240
    seeds = [int(s) for s in sys.argv[2:]] or [1001, 1002, 1003]
    base = config.load()
    t0 = time.perf_counter()
    cfg = config.parse({**base.raw, "seed": TRAIN_SEED, "scheduling": {"method": "fifo"}})
    b, _ = generate(cfg, days)
    process_of = {m.id: m.process for m in cfg.machines}
    model = PdmModel.train(b.rows, b.marks, process_of, cfg.raw.get("pdm"))
    print(f"학습: 시드 {TRAIN_SEED}, {days}일, 1시간 줄 {len(b.rows)}, 정상 구간 {model.n_normal}, "
          f"RUL 학습 줄 {model.n_train_rul}, 평균 수명 {model.mean_life} ({time.perf_counter() - t0:.0f}초)")
    print("주의 기준(잔차):", {m: {k: round(v, 3) for k, v in d.items()} for m, d in model.thr.items()})
    print("단순 임계값(원값):", {m: {k: round(v, 2) for k, v in d.items()} for m, d in model.raw_thr.items()})
    results = []
    for seed in seeds:
        c = config.parse({**base.raw, "seed": seed, "scheduling": {"method": "fifo"}})
        eb, truths = generate(c, days)
        r = evaluate(model, eb, truths, f"평가 시드 {seed}")
        report(r)
        results.append(r)
    return model, results


if __name__ == "__main__":
    main()
