"""예지보전 특징: 센서 값과 설비 이벤트를 시각 순으로 받아, 설비마다 "가공 1시간"(가공 중 1분 요약값 60개)마다 한 줄을 만든다.

정답 표(sim_truth)는 받지 않는다. 쓰는 것은 센서 값과 현장에서도 남는 기록(작업지시 시작, 가공 완료, 공구 교체,
고장·수리, 계획 보전)뿐이다. 같은 코드를 과거 데이터 생성·평가(시뮬레이터에서 바로)와 실시간(DB에서 읽은 값)에 쓴다.

한 줄에 담는 것
- y: 센서별 1시간 평균
- x: "평소 값"을 설명하는 조건의 1시간 평균 = 제품 비율(A, B, C), 공구 교체 뒤 제품별 가공 개수,
  제품별 "가동 이력을 천천히 따라가는 값"(열 기억). 온도는 멈춘 시간만큼 천천히 식고 돌면 천천히 데워지므로,
  "최근에 무엇을 얼마나 돌렸나"를 두 속도(THERMAL_TAU_MIN)로 따라간 값을 준다. 1이면 그 제품으로 충분히 오래 돈 상태
- 교체 뒤 가공 시간(베어링, 냉각), 수리·보전 뒤 가공 시간(원인 무관, 안정화 판단용), 최근 24시간 가공 비율(공장 시간 환산용)
고장·계획 보전으로 멈추면 채우던 1시간은 버린다(고장 전과 수리 뒤 값이 한 줄에 섞이지 않게).

같은 시각에 온 센서 값과 이벤트는 받는 순서와 상관없이 "센서 값 먼저, 이벤트 나중"으로 처리한다.
그래야 시뮬레이터에서 바로 받을 때와 DB에서 시각 순으로 읽을 때 결과가 같다.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

PRODUCTS = ("A", "B", "C")
THERMAL_TAU_MIN = (30.0, 60.0)
N_X = 3 + 3 + 3 * len(THERMAL_TAU_MIN)   # 제품 3 + 공구 교체 뒤 개수 3 + 제품별 열 기억(속도마다 3)
REPLACE_EVENTS = {("repaired", "cause"), ("maintained", "kind")}


@dataclass
class HourRow:
    machine: str
    t_start: float               # 시뮬레이션 시각(분)
    t_end: float
    n: int                       # 표본 수(가공 분)
    run_h: float                 # 이 줄 끝까지 누적 가공 시간(h)
    x: list[float]               # 조건 평균(N_X개)
    y: dict[str, float]          # 센서별 평균
    product: str                 # 가장 많이 깎은 제품
    age_h: dict[str, float]      # 교체 뒤 가공 시간(h): bearing, cooling
    since_fix_h: float           # 마지막 수리·보전(원인 무관)이 끝난 뒤 가공 시간(h)
    run_ratio: float             # 최근 24시간(공장) 중 가공 비율


@dataclass
class Mark:
    """고장·수리·보전 기록. 학습 때 "다음 고장까지 남은 가공 시간"을 셀 때 쓴다(정답 표가 아니라 정비 기록)."""
    machine: str
    run_h: float
    t: float
    type: str                    # breakdown | repaired | maintenance | maintained
    cause: str


@dataclass
class _M:
    metrics: tuple[str, ...]
    product: str | None = None
    tool: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PRODUCTS, 0))
    last_t: float | None = None
    heat: list[float] = field(default_factory=lambda: [0.0] * (3 * len(THERMAL_TAU_MIN)))
    samples: int = 0
    since: dict[str, int] = field(default_factory=lambda: {"bearing": 0, "cooling": 0})
    fixed_at: int = 0
    recent: deque = field(default_factory=deque)
    # 지금 채우는 1시간
    h_n: int = 0
    h_t0: float = 0.0
    h_x: list[float] = field(default_factory=lambda: [0.0] * N_X)
    h_y: dict[str, float] = field(default_factory=dict)
    h_prod: dict[str, int] = field(default_factory=dict)


class HourlyBuilder:
    def __init__(self, metrics_by_machine: dict[str, tuple[str, ...]], hour_samples: int = 60,
                 window_min: float = 1440.0, on_row=None) -> None:
        self.m = {mid: _M(tuple(ms)) for mid, ms in metrics_by_machine.items() if ms}
        self.hour, self.window = hour_samples, window_min
        self.rows: list[HourRow] = []
        self.marks: list[Mark] = []
        self.on_row = on_row
        self._t: float | None = None
        self._readings: dict[str, dict[str, float]] = {}
        self._events: list[tuple[str, str, dict]] = []

    @classmethod
    def for_config(cls, cfg, **kw) -> "HourlyBuilder":
        """1분 요약 센서가 있는 설비만(검사기 Q-01은 제품마다 재는 외경뿐이라 뺀다)."""
        ms = {m.id: tuple(k for k, p in m.sensors.items() if not p.get("per_piece")) for m in cfg.machines}
        return cls(ms, **kw)

    # ---- 받기: 시뮬레이터 Sink와 같은 이름 ----
    def sensor(self, r) -> None:
        self.add_reading(r.t, r.machine, r.metric, r.value)

    def event(self, e) -> None:
        self.add_event(e.t, e.machine, e.type, e.data)

    def truth(self, _t) -> None:
        pass   # 정답 표는 받지 않는다

    def add_reading(self, t: float, machine: str, metric: str, value: float) -> None:
        if machine not in self.m or metric not in self.m[machine].metrics:
            return
        self._advance(t)
        self._readings.setdefault(machine, {})[metric] = value

    def add_event(self, t: float, machine: str, type_: str, data: dict) -> None:
        if machine not in self.m:
            return
        self._advance(t)
        self._events.append((machine, type_, data))

    def flush(self) -> None:
        """지금 시각에 모아 둔 것을 처리한다(입력이 끝났을 때)."""
        if self._t is None:
            return
        t = self._t
        for machine in sorted(self._readings):
            self._sample(t, machine, self._readings[machine])
        for machine, type_, data in self._events:
            self._apply(t, machine, type_, data)
        self._readings, self._events = {}, []

    def _advance(self, t: float) -> None:
        if self._t is not None and t > self._t + 1e-9:
            self.flush()
        if self._t is None or t > self._t:
            self._t = t

    # ---- 처리 ----
    def _apply(self, t: float, machine: str, type_: str, d: dict) -> None:
        s = self.m[machine]
        if type_ == "wo_start" and d.get("product"):
            s.product = d["product"]
        elif type_ == "part_done" and d.get("product") in s.tool:
            s.tool[d["product"]] += 1
        elif type_ == "tool_change":
            s.tool = dict.fromkeys(PRODUCTS, 0)
        elif type_ in ("breakdown", "repaired", "maintenance", "maintained"):
            cause = d.get("cause") or d.get("kind") or ""
            self.marks.append(Mark(machine, s.samples / self.hour, t, type_, cause))
            if type_ in ("breakdown", "maintenance"):
                s.h_n = 0   # 멈추기 전 값과 다시 돈 뒤 값을 한 줄에 섞지 않는다
            if type_ in ("repaired", "maintained"):
                s.fixed_at = s.samples
            if (type_, "cause" if "cause" in d else "kind") in REPLACE_EVENTS and cause in s.since:
                s.since[cause] = s.samples

    def _sample(self, t: float, machine: str, vals: dict[str, float]) -> None:
        s = self.m[machine]
        # 열 기억: 지난 표본 뒤 쉬었던 시간만큼 식고, 이번 1분(가공) 동안 지금 제품 쪽으로 데워진다
        idle = 0.0 if s.last_t is None else max(0.0, t - s.last_t - 1.0)
        prod = s.product or "A"
        for j, tau in enumerate(THERMAL_TAU_MIN):
            keep_idle, keep_run = math.exp(-idle / tau), math.exp(-1.0 / tau)
            for i, p in enumerate(PRODUCTS):
                k = 3 * j + i
                s.heat[k] = s.heat[k] * keep_idle * keep_run + (1 - keep_run) * (1.0 if p == prod else 0.0)
        s.last_t = t
        s.samples += 1
        s.recent.append(t)
        while s.recent and s.recent[0] <= t - self.window:
            s.recent.popleft()
        x = [1.0 if prod == p else 0.0 for p in PRODUCTS] + [float(s.tool[p]) for p in PRODUCTS] + list(s.heat)
        if s.h_n == 0:
            s.h_t0, s.h_x, s.h_y, s.h_prod = t, [0.0] * N_X, {}, {}
        s.h_n += 1
        for i, v in enumerate(x):
            s.h_x[i] += v
        for k, v in vals.items():
            s.h_y[k] = s.h_y.get(k, 0.0) + v
        s.h_prod[prod] = s.h_prod.get(prod, 0) + 1
        if s.h_n >= self.hour:
            n = s.h_n
            row = HourRow(machine, s.h_t0, t, n, s.samples / self.hour, [v / n for v in s.h_x],
                          {k: v / n for k, v in s.h_y.items()}, max(s.h_prod, key=s.h_prod.get),
                          {k: (s.samples - v) / self.hour for k, v in s.since.items()},
                          (s.samples - s.fixed_at) / self.hour, len(s.recent) / self.window)
            s.h_n = 0
            self.rows.append(row)
            if self.on_row:
                self.on_row(row)
