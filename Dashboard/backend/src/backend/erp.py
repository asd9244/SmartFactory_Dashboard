"""ERP 규칙: 주문 만들기, 여유 수량, 완제품 재고, 출하, 재주문점 발주. 입출력 없음.

결정 0014(주문·자재·원가), 0017(불량 부족분: 여유 수량 2% + 완제품 재고 + 보충 LOT).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from simulator.config import FactoryConfig

from .mes import LotPlan, Order, split_qty


def _at(cfg: FactoryConfig, day: int, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return cfg.start_time.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(days=day)


def order_window(cfg: FactoryConfig, day: int) -> tuple[datetime, datetime]:
    """day번째 날 주문이 들어오는 시간대 [시작, 끝)."""
    start, end = cfg.raw["orders"]["hours"]
    return _at(cfg, day, start), _at(cfg, day, end)


def orders_for_day(cfg: FactoryConfig, day: int) -> tuple[datetime, list[Order]]:
    """day번째 날(0부터)의 ERP 주문(들어오는 시각 순). 주문마다 시간대 안의 무작위 분에 들어온다.
    시드와 날짜로 정해지므로 몇 번 불러도 같다. 첫 값은 그날 시간대의 시작."""
    o = cfg.raw["orders"]
    start, end = order_window(cfg, day)
    span = int((end - start).total_seconds() // 60)
    r = random.Random(f"{cfg.seed}:orders:{day}")
    tag = start.strftime("%Y%m%d")
    n = r.randint(*o["per_day"])
    arrivals = sorted(r.randrange(span) for _ in range(n))
    out = []
    for i, minute in enumerate(arrivals):
        created = start + timedelta(minutes=minute)
        customer = r.choice(o["customers"])
        product = r.choice(o["products"])
        qty = r.randint(*o["qty"])
        due = created + timedelta(days=r.randint(*o["due_days"]))
        out.append(Order(f"O{tag}-{i + 1:02d}", customer, product, qty, due, created))
    return start, out


def make_qty(need: int, overage: float) -> int:
    """모자랄 수량 need를 채우려고 만들 수량: 여유 수량을 더해 올림. need가 0 이하면 0."""
    return math.ceil(need * (1 + overage) - 1e-9) if need > 0 else 0


def material_of(cfg: FactoryConfig, product: str) -> str:
    return cfg.products[product]["material"]


def lots_for(cfg: FactoryConfig, order_id: str, product: str, qty: int, created: datetime,
             kind: str = "order", start_no: int = 1) -> list[LotPlan]:
    """qty개를 최대 LOT 크기로 고르게 나눈다. kind=order는 <주문>-L<번호>, makeup(보충)은 <주문>-R<번호>."""
    if qty <= 0:
        return []
    tag = "L" if kind == "order" else "R"
    sizes = split_qty(qty, cfg.raw["orders"]["max_lot_size"])
    return [LotPlan(f"{order_id}-{tag}{start_no + k}", order_id, product, q, "", created, kind,
                    material_of(cfg, product))
            for k, q in enumerate(sizes)]


@dataclass(frozen=True)
class OrderGoods:
    """주문 하나의 수량 현황."""
    order_id: str
    product: str
    qty: int             # 주문 수량
    allocated: int       # 완제품 재고에서 끌어 쓴 수량
    good: int            # 이 주문의 LOT에서 나온 양품
    all_inspected: bool  # 이 주문의 LOT이 모두 검사를 마쳤는지
    shipped: bool


def excess(o: OrderGoods) -> int:
    """주문 수량을 넘는 양품(여유 수량에서 남은 것)."""
    return max(0, o.good + o.allocated - o.qty)


def free_stock(orders: list[OrderGoods]) -> dict[str, int]:
    """제품별 여유 재고 = 주문마다 남은 양품의 합 - 재고에서 끌어 쓴 수량의 합."""
    out: dict[str, int] = {}
    for o in orders:
        out[o.product] = out.get(o.product, 0) + excess(o) - o.allocated
    return out


def ready_to_ship(o: OrderGoods) -> bool:
    return not o.shipped and o.good + o.allocated >= o.qty


def shortfall(o: OrderGoods) -> int:
    """LOT이 모두 검사를 마쳤는데도 모자란 수량(보충이 필요한 수량). 아직 검사 중이면 0."""
    if o.shipped or not o.all_inspected:
        return 0
    return max(0, o.qty - o.good - o.allocated)


def reorders(position: int, reorder_point: int, order_qty: int) -> int:
    """재고 위치가 재주문점 아래면 몇 번 발주할지(재주문점 이상이 될 때까지)."""
    n = 0
    while position + n * order_qty < reorder_point:
        n += 1
    return n


def material_ready(stock: int, incoming: list[tuple[float, int]], needs: list[int], now: float,
                   lead_min: float) -> list[float]:
    """자재를 기다리는 LOT마다(먼저 만든 순서) 자재가 갖춰지는 예상 시각(분).

    stock: 지금 재고, incoming: (입고 예정 시각, 수량) 목록, needs: LOT별 필요 수량.
    입고 예정으로도 모자라면 지금 발주한다고 보고 now + lead_min.
    """
    arrivals = sorted(incoming)
    out, have, i, demand = [], stock, 0, 0
    t = now
    for need in needs:
        demand += need
        while have < demand and i < len(arrivals):
            t, q = max(now, arrivals[i][0]), arrivals[i][1]
            have += q
            i += 1
        out.append(t if have >= demand else now + lead_min)
    return out
