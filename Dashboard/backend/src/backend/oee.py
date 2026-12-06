"""OEE 계산 (명세 6절). 입출력 없음.

- 계획 가동 시간 = 전체 시간 - 계획 정지(교대 인수인계, 비근무) - 계획 보전
- 가동률 = 실제 가공 시간 / 계획 가동 시간. 셋업·짧은 정지·공구 교체·대기는 비가동
- 성능 = (표준 가공 시간 x 생산 수량) / 실제 가공 시간
- 품질 = 양품 수 / 검사한 수 (이 설비가 만든 제품 중 검사를 마친 것, 결정 0011)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

PLANNED_STOPS = ("HANDOVER", "OFF", "MAINT")   # 계획 정지(인수인계, 비근무, 계획 보전): 계획 가동 시간에서 뺀다(결정 0006)
RUN = "RUN"


def state_minutes(changes: list[tuple[datetime, str]], before: str | None,
                  t0: datetime, t1: datetime) -> dict[str, float]:
    """[t0, t1] 동안 상태별 머문 시간(분). changes는 구간 안의 상태 변화(시각 순), before는 t0 직전 상태."""
    out: dict[str, float] = {}
    cur, since = before, t0
    for ts, state in changes:
        if ts <= t0:
            cur = state
            continue
        if ts > t1:
            break
        if cur is not None:
            out[cur] = out.get(cur, 0.0) + (ts - since).total_seconds() / 60
        cur, since = state, ts
    if cur is not None:
        out[cur] = out.get(cur, 0.0) + (t1 - since).total_seconds() / 60
    return out


@dataclass
class Oee:
    minutes: dict[str, float]
    planned_min: float
    run_min: float
    availability: float | None
    performance: float | None
    quality: float | None
    oee: float | None
    produced: int
    inspected: int
    good: int
    idle_share: float | None = None          # 계획 가동 시간 중 대기 비율(병목이 아니면 높은 게 정상)
    losses: dict[str, float] = field(default_factory=dict)


def compute(minutes: dict[str, float], std_total_min: float, produced: int, inspected: int, good: int) -> Oee:
    total = sum(minutes.values())
    planned = total - sum(minutes.get(s, 0.0) for s in PLANNED_STOPS)
    run = minutes.get(RUN, 0.0)
    a = run / planned if planned > 0 else None
    p = std_total_min / run if run > 0 else None
    q = good / inspected if inspected > 0 else None
    oee = a * p * q if None not in (a, p, q) else None
    losses = {s: m for s, m in minutes.items() if s != RUN and s not in PLANNED_STOPS}
    idle = minutes.get("IDLE", 0.0) / planned if planned > 0 else None
    return Oee(minutes, planned, run, a, p, q, oee, produced, inspected, good, idle, losses)
