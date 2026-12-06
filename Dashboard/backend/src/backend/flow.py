"""생산 흐름 화면(5-2, 결정 0024): LOT마다 지금 어느 단계에 있는지, 막힘, 공정별 평균 대기·가공.

단계: 자재 대기(material) → 공정(선반·밀링·연마·검사) → 출하 대기(ship) → 출하(shipped).
공정 단계에서는 가공 중(running)이거나 그 공정 앞에서 기다린다.
막힘 = 자재 대기나 공정 앞에서 blocked_wait_hours보다 오래 기다림(출하 대기는 다른 LOT을 기다리는 것이라 뺀다).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

MATERIAL, SHIP, SHIPPED = "material", "ship", "shipped"


@dataclass
class Step:
    wo_id: str
    seq: int
    process: str
    machine: str
    qty: int
    planned_start: datetime
    planned_end: datetime
    start: datetime | None
    done: datetime | None
    produced: int
    good: int
    bad: int
    ready: datetime | None = None    # 이 공정을 시작할 수 있게 된 시각(앞 공정 끝, 첫 공정은 자재 출고)


@dataclass
class Lot:
    lot_id: str
    order_id: str
    product: str
    qty: int
    kind: str
    material: str
    material_lot: str | None
    created: datetime
    issued: datetime | None
    steps: list[Step] = field(default_factory=list)
    stage: str = MATERIAL           # material | 공정 이름 | ship | shipped
    seq: int = 0                    # 공정 단계면 공정 순번
    running: bool = False
    since: datetime | None = None   # 지금 단계에 들어온 시각(대기면 기다리기 시작한 시각)
    step: Step | None = None        # 지금 공정의 작업지시

    def wait_hours(self, now: datetime) -> float:
        return 0.0 if self.running or self.since is None else (now - self.since).total_seconds() / 3600

    def blocked(self, now: datetime, hours: float) -> bool:
        return (self.stage not in (SHIP, SHIPPED) and not self.running and self.wait_hours(now) > hours)


def build_lots(lot_rows: list[dict], wo_rows: list[dict], shipped: dict[str, datetime | None]) -> list[Lot]:
    """DB 행으로 LOT을 만들고 지금 단계를 정한다. shipped: 주문 ID → 출하 시각."""
    by_lot: dict[str, list[Step]] = {}
    for w in wo_rows:
        by_lot.setdefault(w["lot_id"], []).append(Step(
            w["wo_id"], w["seq"], w["process"], w["machine_id"], w["qty"], w["planned_start"], w["planned_end"],
            w["started_ts"], w["done_ts"], int(w["produced"] or 0), int(w["good"] or 0), int(w["bad"] or 0)))
    lots = []
    for r in lot_rows:
        lot = Lot(r["lot_id"], r["order_id"], r["product"], r["qty"], r["kind"], r["material"], r["material_lot"],
                  r["created_ts"], r["issued_ts"], sorted(by_lot.get(r["lot_id"], []), key=lambda s: s.seq))
        _place(lot, shipped.get(lot.order_id))
        lots.append(lot)
    return lots


def _place(lot: Lot, shipped: datetime | None) -> None:
    ready = lot.issued
    for s in lot.steps:
        s.ready = ready
        ready = s.done
    if shipped is not None:
        lot.stage, lot.since = SHIPPED, shipped
        return
    if lot.issued is None or not lot.steps:
        lot.stage, lot.since = MATERIAL, lot.created
        return
    for s in lot.steps:
        if s.done is None:
            lot.stage, lot.seq, lot.step = s.process, s.seq, s
            lot.running = s.start is not None
            lot.since = s.start if lot.running else s.ready
            return
    lot.stage, lot.since = SHIP, lot.steps[-1].done


def _hours(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 3600


def process_stats(lots: list[Lot], since: datetime) -> dict[str, dict]:
    """공정마다 since 뒤에 끝난 작업의 평균 대기(시작 - 시작 가능 시각)·평균 가공(끝 - 시작) 시간."""
    acc: dict[str, dict[str, list[float]]] = {}
    for lot in lots:
        for s in lot.steps:
            if s.done is None or s.done < since or s.start is None:
                continue
            a = acc.setdefault(s.process, {"wait": [], "run": []})
            a["run"].append(_hours(s.start, s.done))
            if s.ready is not None:
                a["wait"].append(max(0.0, _hours(s.ready, s.start)))
    return {p: {"avg_wait_hours": _avg(a["wait"]), "avg_run_hours": _avg(a["run"]), "n": len(a["run"])}
            for p, a in acc.items()}


def lead_stats(lots: list[Lot], orders: list[dict], since: datetime) -> dict:
    """since 뒤에 출하한 주문(만든 LOT이 있는 것): 주문부터 출하까지 평균 시간, 그중 대기 비율.
    대기 비율 = 1 - (LOT마다 공정 가공 시간 합) / (LOT마다 주문 접수부터 마지막 검사까지)."""
    created = {o["order_id"]: o["created_ts"] for o in orders}
    has_lot = {lot.order_id for lot in lots}
    leads = [_hours(o["created_ts"], o["shipped_ts"]) for o in orders
             if o["shipped_ts"] is not None and o["shipped_ts"] >= since and o["order_id"] in has_lot]
    run = span = 0.0
    for lot in lots:
        if lot.stage != SHIPPED or lot.since < since or not lot.steps or lot.steps[-1].done is None:
            continue
        run += sum(_hours(s.start, s.done) for s in lot.steps if s.start and s.done)
        span += _hours(created[lot.order_id], lot.steps[-1].done)
    return {"avg_lead_hours": _avg(leads), "wait_pct": round(100 * (1 - run / span), 1) if span > 0 else None,
            "n": len(leads)}


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 2) if xs else None


def day_start(now: datetime, tz) -> datetime:
    """공장 시간대로 오늘 0시."""
    return now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)


def since_days(now: datetime, days: float) -> datetime:
    return now - timedelta(days=days)
