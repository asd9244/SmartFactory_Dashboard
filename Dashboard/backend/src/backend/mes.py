"""MES 계획: 주문 -> 제품 LOT -> 작업지시. 입출력 없음(실시간·과거 데이터 생성 양쪽에서 쓴다).

2일차 배정 규칙(결정 0008): 먼저 들어온 LOT부터, 공정마다 가장 먼저 비는 설비에 맡긴다.
5일차에 OR-Tools 스케줄러로 바꾼다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from simulator.config import FactoryConfig
from simulator.core import ShiftCalendar


@dataclass(frozen=True)
class Order:
    order_id: str
    customer: str
    product: str
    qty: int
    due_ts: datetime
    created_ts: datetime


@dataclass(frozen=True)
class LotPlan:
    lot_id: str
    order_id: str
    product: str
    qty: int
    material_lot: str
    created_ts: datetime


@dataclass(frozen=True)
class WorkOrderPlan:
    wo_id: str
    lot_id: str
    seq: int
    process: str
    machine_id: str
    product: str
    qty: int
    planned_start: datetime
    planned_end: datetime
    created_ts: datetime

    def payload(self, material_lot: str = "") -> dict:
        """시뮬레이터로 하달하는 내용."""
        return {"wo_id": self.wo_id, "lot_id": self.lot_id, "seq": self.seq, "process": self.process,
                "machine": self.machine_id, "product": self.product, "qty": self.qty,
                "material_lot": material_lot,
                "planned_start": self.planned_start.isoformat(), "planned_end": self.planned_end.isoformat()}


@dataclass(frozen=True)
class MachineLoad:
    """설비의 계획상 상태: 언제 비고, 마지막에 어떤 제품을 하는지(셋업이 필요한지 판단)."""
    free_at: float = 0.0          # 시뮬레이션 시각(분)
    product: str | None = None


def split_qty(qty: int, max_lot: int) -> list[int]:
    """수량을 max_lot 이하 묶음으로 고르게 나눈다. 60, 50 -> [30, 30]."""
    n = math.ceil(qty / max_lot)
    base, extra = divmod(qty, n)
    return [base + 1] * extra + [base] * (n - extra)


class Planner:
    def __init__(self, cfg: FactoryConfig) -> None:
        self.cfg = cfg
        self.cal = ShiftCalendar(cfg)
        self.by_process = {p: [m.id for m in cfg.machines if m.process == p] for p in cfg.processes}
        lo, hi = cfg.raw["setup_min"]
        self.setup_est = (lo + hi) / 2   # 계획에는 셋업 시간 평균을 쓴다

    def plan_lot(self, lot: LotPlan, now: datetime, loads: dict[str, MachineLoad]) -> list[WorkOrderPlan]:
        """LOT 하나의 공정별 작업지시. loads는 배정 결과로 갱신된다."""
        cfg, cal = self.cfg, self.cal
        ready = cfg.minutes_of(now)   # 이 LOT이 다음 공정을 시작할 수 있는 시각
        out = []
        for seq, process in enumerate(cfg.processes, 1):
            best = None
            for m in self.by_process[process]:
                load = loads.get(m, MachineLoad())
                start = cal.add_work(max(ready, load.free_at), 0)   # 근무 시간으로 맞춘다
                work = lot.qty * cfg.std_time(lot.product, process)
                if load.product != lot.product:
                    work += self.setup_est
                end = cal.add_work(start, work)
                if best is None or (start, end) < (best[1], best[2]):   # 가장 먼저 비는 설비, 같으면 먼저 끝나는 쪽
                    best = (m, start, end)
            m, start, end = best
            loads[m] = replace(loads.get(m, MachineLoad()), free_at=end, product=lot.product)
            out.append(WorkOrderPlan(f"{lot.lot_id}-{seq}", lot.lot_id, seq, process, m, lot.product, lot.qty,
                                     cfg.factory_time(start), cfg.factory_time(end), now))
            ready = end
        return out


def temp_orders_for_day(cfg: FactoryConfig, day: int) -> tuple[datetime, list[Order]]:
    """day번째 날(0부터)의 임시 주문과 주문 시각."""
    t = cfg.raw["temp_orders"]
    h, m = map(int, t["release_time"].split(":"))
    first = cfg.start_time.replace(hour=h, minute=m, second=0, microsecond=0)
    release = first + timedelta(days=day)
    due = release + timedelta(days=t["due_days"])
    tag = release.strftime("%Y%m%d")
    return release, [Order(f"T{tag}-{i + 1:02d}", o["customer"], o["product"], int(o["qty"]), due, release)
                     for i, o in enumerate(t["daily"])]


def lots_for_order(cfg: FactoryConfig, order: Order) -> list[LotPlan]:
    sizes = split_qty(order.qty, cfg.raw["temp_orders"]["max_lot_size"])
    material = f"RB-{order.order_id[1:]}"   # 2일차: 재고 제한 없는 가상 환봉 LOT(결정 0008)
    return [LotPlan(f"{order.order_id}-L{k + 1}", order.order_id, order.product, q, material, order.created_ts)
            for k, q in enumerate(sizes)]
