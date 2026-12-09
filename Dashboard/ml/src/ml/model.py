"""예지보전 모델: 이상 탐지(보정 잔차) + RUL(그래디언트 부스팅 회귀). 정답 표(sim_truth)는 쓰지 않는다.

학습 재료는 features.HourlyBuilder가 만든 1시간 줄(rows)과 정비 기록(marks: 고장·수리·보전)뿐이다.

1. 평소 값(기준선): 설비·센서마다 "제품 비율 + 공구 교체 뒤 가공 개수 + 예열"로 1시간 평균을 맞히는 선형 회귀.
   정상 구간으로만 학습한다. 정상 구간 = 고장 전과 데이터 끝 전 before_failure_hours(가공 시간)와
   수리·보전 직후 settle_hours(안정화: 냉각수처럼 고친 뒤에도 한동안 값이 남는다)는 빼고,
   베어링을 교체한 적 있는 설비는 교체 뒤 after_replace_hours까지만.
2. 잔차 = 실제 - 평소 값. 주의 기준 = 정상 구간 잔차의 threshold_percentile 백분위.
   주의 = 잔차가 기준을 센서별 consecutive시간 연속 넘음. 이상 점수 = 잔차 / 주의 기준(센서 중 가장 큰 값).
3. RUL: 고장 원인(베어링, 냉각)마다, 그 원인으로 고장 난 적 있는 공정의 설비에 쓴다.
   대표 센서 = 그 원인 고장 전 24시간에 잔차 비율이 정상 때보다 가장 크게 오른 센서(학습 데이터에서 고른다).
   학습 줄 = 그 원인 고장으로 끝난 구간에서 대표 센서의 잔차 비율이 gate 이상인 시간. 정답 = 그 고장까지 남은 가공 시간(정비 기록).
   입력 = 센서별 잔차 비율(지금, 최근 3시간 평균, 6시간 변화) + 교체 뒤 가공 시간.
   경고 = RUL이 warn_hours 이하. 공장 시간 RUL = 가공 시간 RUL / 최근 24시간 가공 비율.
4. 비교 기준(단순 임계값): 설비·센서마다 원값 1시간 평균의 고정 기준 하나(정상 구간 백분위, 제품 구분 없음), 연속 규칙은 같다.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

import numpy as np
from sklearn.ensemble import GradientBoostingRegressor

from .features import PRODUCTS, THERMAL_TAU_MIN, HourRow, Mark

DEFAULTS = {
    "normal": {"after_replace_hours": 40, "before_failure_hours": 60, "settle_hours": 3},
    "threshold_percentile": 99.9,
    "consecutive": {"default": 3},
    "rul": {"gate": 0.5, "warn_hours": 24},
}
PREDICTABLE = ("bearing", "cooling")   # 조짐이 있는 고장. 돌발 고장(random)은 예측 대상이 아니다


def settings(raw_pdm: dict | None) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    for k, v in (raw_pdm or {}).items():
        out[k] = {**out.get(k, {}), **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


@dataclass
class Score:
    machine: str
    t_end: float
    score: float                       # 이상 점수 = 잔차 / 주의 기준 (센서 중 최대)
    ratio: dict[str, float]            # 센서별 잔차 / 주의 기준
    resid: dict[str, float]            # 센서별 잔차(단위 그대로)
    alarm: bool                        # 주의: 연속 규칙을 채움
    level: int                         # 0 정상, 1 주의, 2 경고(보전 권고)
    cause: str | None                  # RUL 대상 고장(이 설비에 해당하는 것)
    rul_run_h: float | None            # 남은 가공 시간(이상 점수가 gate 아래면 None)
    rul_cal_h: float | None            # 공장 시간으로 환산
    top: str | None                    # 근거: 가장 벗어난 센서
    slope6: float | None               # 근거: 그 센서 잔차의 최근 6시간 변화
    product: str
    baseline_alarm: bool               # 비교 기준(단순 임계값) 알람


def _segments_until(marks: list[Mark], machine: str, cause: str) -> list[tuple[float, float, bool]]:
    """(교체 시각 run_h, 끝 run_h, 고장으로 끝났나). 교체 = 그 원인 수리 또는 계획 보전."""
    out, start = [], 0.0
    for mk in marks:
        if mk.machine != machine or mk.cause != cause:
            continue
        if mk.type == "breakdown":
            out.append((start, mk.run_h, True))
        elif mk.type == "maintenance":
            out.append((start, mk.run_h, False))
        elif mk.type in ("repaired", "maintained"):
            start = mk.run_h
    return out


def _until_next_breakdown(rows: list[HourRow], marks: list[Mark], machine: str) -> np.ndarray:
    """줄마다 다음 고장(원인 무관)까지 남은 가공 시간. 없으면 inf."""
    bks = sorted(mk.run_h for mk in marks if mk.machine == machine and mk.type == "breakdown")
    out = np.full(len(rows), np.inf)
    j = 0
    for i, r in enumerate(rows):
        while j < len(bks) and bks[j] < r.run_h - 1e-9:
            j += 1
        if j < len(bks):
            out[i] = bks[j] - r.run_h
    return out


@dataclass
class PdmModel:
    cfg: dict
    coef: dict[str, dict[str, np.ndarray]] = field(default_factory=dict)       # 설비 -> 센서 -> 기준선 계수
    thr: dict[str, dict[str, float]] = field(default_factory=dict)             # 주의 기준(잔차)
    raw_thr: dict[str, dict[str, float]] = field(default_factory=dict)         # 단순 임계값(원값)
    process_of: dict[str, str] = field(default_factory=dict)
    causes_by_process: dict[str, list[str]] = field(default_factory=dict)
    rul: dict[str, GradientBoostingRegressor] = field(default_factory=dict)
    rul_metrics: dict[str, list[str]] = field(default_factory=dict)            # 원인 -> 입력 센서 순서
    signature: dict[str, str] = field(default_factory=dict)                    # 원인 -> 대표 센서
    mean_life: dict[str, float] = field(default_factory=dict)                  # 비교 기준: 평균 수명(가공 h)
    mean_rul_gated: dict[str, float] = field(default_factory=dict)             # 비교 기준: 주의 근처 평균 남은 시간
    n_normal: dict[str, int] = field(default_factory=dict)
    n_train_rul: dict[str, int] = field(default_factory=dict)

    # ---- 학습 ----
    @classmethod
    def train(cls, rows: list[HourRow], marks: list[Mark], process_of: dict[str, str], raw_pdm: dict | None = None,
              random_state: int = 0) -> "PdmModel":
        s = settings(raw_pdm)
        model = cls(cfg=s, process_of=dict(process_of))
        by_m: dict[str, list[HourRow]] = {}
        for r in rows:
            by_m.setdefault(r.machine, []).append(r)
        normal_cfg = s["normal"]
        pct = s["threshold_percentile"]
        for m, rs in by_m.items():
            had_bearing = any(mk.machine == m and mk.cause == "bearing" and mk.type in ("repaired", "maintained")
                              for mk in marks)
            # 다음 고장까지, 그리고 데이터 끝까지(그 뒤에 고장 났는지 아직 모른다) 남은 가공 시간
            to_bk = np.minimum(_until_next_breakdown(rs, marks, m), np.array([rs[-1].run_h - r.run_h for r in rs]))
            normal = np.array([to_bk[i] > normal_cfg["before_failure_hours"]
                               and r.since_fix_h >= normal_cfg["settle_hours"]
                               and (not had_bearing or r.age_h["bearing"] < normal_cfg["after_replace_hours"])
                               for i, r in enumerate(rs)])
            model.n_normal[m] = int(normal.sum())
            X = np.array([r.x for r in rs])
            model.coef[m], model.thr[m], model.raw_thr[m] = {}, {}, {}
            for metric in rs[0].y:
                y = np.array([r.y[metric] for r in rs])
                coef, *_ = np.linalg.lstsq(X[normal], y[normal], rcond=None)
                res = y[normal] - X[normal] @ coef
                model.coef[m][metric] = coef
                model.thr[m][metric] = max(float(np.percentile(res, pct)), 1e-6)
                model.raw_thr[m][metric] = float(np.percentile(y[normal], pct))
        # RUL
        for cause in PREDICTABLE:
            procs = sorted({process_of[mk.machine] for mk in marks if mk.cause == cause and mk.type == "breakdown"})
            if not procs:
                continue
            for p in procs:
                model.causes_by_process.setdefault(p, []).append(cause)
            # 1) 대표 센서: 고장 전 24시간 잔차 비율 평균 - 그 밖의 시간 평균이 가장 큰 센서
            scored_by_m, near, far = {}, defaultdict(list), defaultdict(list)
            for m, rs in by_m.items():
                if process_of[m] not in procs:
                    continue
                scorer = MachineScorer(model, m)
                scored_by_m[m] = (scorer, [scorer.push(r, with_rul=False) for r in rs])
                segs = [(a, b) for a, b, failed in _segments_until(marks, m, cause) if failed]
                for r, sc in zip(rs, scored_by_m[m][1]):
                    is_near = any(b - 24 <= r.run_h <= b for a, b in segs)
                    for k, v in sc.ratio.items():
                        (near if is_near else far)[k].append(v)
            sig = max(near, key=lambda k: np.mean(near[k]) - np.mean(far[k]))
            model.signature[cause] = sig
            # 2) RUL 학습 줄
            feats, labels, lives, metrics = [], [], [], None
            for m, (scorer, scored) in scored_by_m.items():
                rs = by_m[m]
                metrics = metrics or sorted(rs[0].y)
                for a, b, failed in _segments_until(marks, m, cause):
                    if not failed:
                        continue
                    lives.append(b - a)
                    for i, r in enumerate(rs):
                        if (a < r.run_h <= b and scored[i].ratio.get(sig, 0.0) >= s["rul"]["gate"]
                                and r.since_fix_h >= normal_cfg["settle_hours"]):
                            feats.append(scorer.features[i])
                            labels.append(b - r.run_h)
            if not feats:
                continue
            reg = GradientBoostingRegressor(n_estimators=300, max_depth=3, learning_rate=0.05, subsample=0.8,
                                            loss="absolute_error", random_state=random_state)
            reg.fit(np.array(feats), np.array(labels))
            model.rul[cause] = reg
            model.rul_metrics[cause] = metrics
            model.mean_life[cause] = float(np.mean(lives))
            model.mean_rul_gated[cause] = float(np.median(labels))
            model.n_train_rul[cause] = len(labels)
        return model

    def usual(self, machine: str, metric: str, product: str, tool_count: float = 0.0) -> float | None:
        """기준선이 말하는 "평소 값": 이 제품만 충분히 오래 돌려 데워진 상태, 공구 교체 뒤 tool_count개 가공."""
        c = self.coef.get(machine, {}).get(metric)
        if c is None or product not in PRODUCTS:
            return None
        i = PRODUCTS.index(product)
        x = np.zeros(len(c))
        x[i] = 1.0
        x[len(PRODUCTS) + i] = tool_count
        for j in range(len(THERMAL_TAU_MIN)):
            x[2 * len(PRODUCTS) + len(PRODUCTS) * j + i] = 1.0
        return float(x @ c)

    def residuals(self, r: HourRow) -> dict[str, float]:
        x = np.array(r.x)
        return {k: float(r.y[k] - x @ c) for k, c in self.coef.get(r.machine, {}).items() if k in r.y}


class MachineScorer:
    """설비 하나의 1시간 줄을 차례로 받아 점수를 낸다(연속 규칙과 6시간 변화를 위해 최근 줄을 기억)."""

    def __init__(self, model: PdmModel, machine: str) -> None:
        self.model, self.machine = model, machine
        self.hist: deque = deque(maxlen=7)       # 최근 잔차 비율
        self.run: dict[str, int] = {}             # 센서별 연속으로 기준을 넘은 시간
        self.raw_run: dict[str, int] = {}
        self.features: list[list[float]] = []     # 학습 때 RUL 입력을 모아 둔다
        self.last_age: dict[str, float] = {}
        s = model.cfg
        self.consec = s["consecutive"]
        causes = model.causes_by_process.get(model.process_of.get(machine, ""), [])
        self.cause = causes[0] if causes else None

    def _k(self, metric: str) -> int:
        return int(self.consec.get(metric, self.consec.get("default", 3)))

    def push(self, r: HourRow, with_rul: bool = True) -> Score:
        m = self.model
        # 부품을 새로 바꿨으면(교체 뒤 가공 시간이 줄었으면) 그 전 기록은 잊는다
        if any(v < self.last_age.get(k, 0.0) - 1e-6 for k, v in r.age_h.items()):
            self.hist.clear()
            self.run, self.raw_run = {}, {}
        self.last_age = dict(r.age_h)
        res = m.residuals(r)
        thr = m.thr.get(self.machine, {})
        ratio = {k: v / thr[k] for k, v in res.items() if k in thr}
        settling = r.since_fix_h < m.cfg["normal"]["settle_hours"]   # 수리·보전 직후 안정화 중: 경보를 내지 않는다
        alarm = False
        for k, v in ratio.items():
            self.run[k] = self.run.get(k, 0) + 1 if v > 1.0 and not settling else 0
            alarm |= self.run[k] >= self._k(k)
        base = False
        for k, v in r.y.items():
            lim = m.raw_thr.get(self.machine, {}).get(k)
            if lim is None:
                continue
            self.raw_run[k] = self.raw_run.get(k, 0) + 1 if v > lim else 0
            base |= self.raw_run[k] >= self._k(k)
        self.hist.append(ratio)
        score = max(ratio.values()) if ratio else 0.0
        top = max(ratio, key=ratio.get) if ratio else None
        old = self.hist[0] if len(self.hist) == self.hist.maxlen else None
        slope6 = (res[top] - old.get(top, 0.0) * thr[top]) if (top and old) else None
        # RUL 입력: 센서별 (지금, 최근 3시간 평균, 6시간 변화) + 교체 뒤 가공 시간
        feats = None
        if self.cause:
            metrics = m.rul_metrics.get(self.cause) or sorted(ratio)
            recent = list(self.hist)[-3:]
            feats = []
            for k in metrics:
                now = ratio.get(k, 0.0)
                feats += [now, sum(h.get(k, 0.0) for h in recent) / len(recent),
                          now - (old.get(k, 0.0) if old else now)]
            feats.append(r.age_h.get(self.cause, 0.0))
            self.features.append(feats)
        rul = cal = None
        level = 1 if alarm else 0
        sig = m.signature.get(self.cause) if self.cause else None
        if with_rul and not settling and self.cause in m.rul and ratio.get(sig, 0.0) >= m.cfg["rul"]["gate"]:
            rul = max(0.0, float(m.rul[self.cause].predict(np.array([feats]))[0]))
            cal = rul / max(r.run_ratio, 0.05)
            if rul <= m.cfg["rul"]["warn_hours"]:
                level = 2
        return Score(self.machine, r.t_end, score, ratio, res, alarm, level, self.cause, rul, cal, top, slope6,
                     r.product, base)


def score_all(model: PdmModel, rows: list[HourRow]) -> list[Score]:
    """여러 설비의 줄을 시각 순으로 점수 매긴다(평가·과거 기간 알람 이력용)."""
    scorers: dict[str, MachineScorer] = {}
    out = []
    for r in rows:
        sc = scorers.setdefault(r.machine, MachineScorer(model, r.machine))
        out.append(sc.push(r))
    return out
