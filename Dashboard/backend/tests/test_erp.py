"""ERP 규칙: 주문, 여유 수량, 완제품 재고, 출하, 보충, 재주문점, 자재 입고 예상."""
from datetime import timedelta

import pytest

from backend import erp
from backend.erp import OrderGoods
from simulator import config

CFG = config.load()
ORD = CFG.raw["orders"]


def test_orders_follow_config_and_are_reproducible():
    days = [erp.orders_for_day(CFG, d) for d in range(60)]
    assert days[3] == erp.orders_for_day(CFG, 3)                    # 같은 시드·같은 날 -> 같은 주문
    start, orders = days[1]
    assert start == CFG.start_time + timedelta(days=1)          # 시뮬레이션 1일째 08:00(시간대 시작)
    assert orders[0].order_id == f"O{start:%Y%m%d}-01"
    allo = [o for _, os_ in days for o in os_]
    # 주문마다 08:00~18:00 안의 다른 시각에 들어오고, ID 순번은 들어온 순서
    for s, os_ in days:
        assert all(s <= o.created_ts < s + timedelta(hours=10) for o in os_)
        assert [o.created_ts for o in os_] == sorted(o.created_ts for o in os_)
    assert len({o.created_ts.time() for o in allo}) > 100
    assert all(ORD["per_day"][0] <= len(os_) <= ORD["per_day"][1] for _, os_ in days)
    assert all(ORD["qty"][0] <= o.qty <= ORD["qty"][1] for o in allo)
    assert {(o.due_ts - o.created_ts).days for o in allo} == set(range(ORD["due_days"][0], ORD["due_days"][1] + 1))
    assert {o.product for o in allo} == {"A", "B", "C"}
    assert 130 <= sum(o.qty for o in allo) / 60 <= 185            # 하루 평균 약 157개


def test_other_seed_other_orders():
    other = config.parse({**CFG.raw, "seed": 7})
    assert erp.orders_for_day(CFG, 0)[1] != erp.orders_for_day(other, 0)[1]


@pytest.mark.parametrize("need,expected", [(30, 31), (50, 51), (70, 72), (1, 2), (0, 0), (-3, 0)])
def test_make_qty_adds_2_percent_rounded_up(need, expected):
    assert erp.make_qty(need, 0.02) == expected


def test_lots_split_and_material():
    t = CFG.start_time
    lots = erp.lots_for(CFG, "O1", "C", 72, t)
    assert [(lt.lot_id, lt.qty) for lt in lots] == [("O1-L1", 36), ("O1-L2", 36)]
    assert lots[0].material == "스테인리스 환봉" and lots[0].kind == "order"
    mk = erp.lots_for(CFG, "O1", "A", 2, t, kind="makeup", start_no=1)
    assert [(lt.lot_id, lt.qty, lt.material) for lt in mk] == [("O1-R1", 2, "탄소강 환봉")]


def g(oid, product, qty, good, allocated=0, all_inspected=False, shipped=False):
    return OrderGoods(oid, product, qty, allocated, good, all_inspected, shipped)


def test_free_stock_from_leftovers_minus_used():
    orders = [g("o1", "A", 50, 51, all_inspected=True, shipped=True),    # 1개 남음
              g("o2", "A", 30, 0, allocated=1),                          # 그 1개를 끌어 씀
              g("o3", "B", 30, 31, all_inspected=True, shipped=True)]
    assert erp.free_stock(orders) == {"A": 0, "B": 1}


def test_ship_when_good_plus_allocated_reaches_qty():
    assert erp.ready_to_ship(g("o", "A", 30, 29, allocated=1))
    assert not erp.ready_to_ship(g("o", "A", 30, 28, allocated=1))
    assert not erp.ready_to_ship(g("o", "A", 30, 31, shipped=True))


def test_shortfall_only_after_all_lots_inspected():
    assert erp.shortfall(g("o", "A", 30, 28, all_inspected=False)) == 0
    assert erp.shortfall(g("o", "A", 30, 28, all_inspected=True)) == 2
    assert erp.shortfall(g("o", "A", 30, 31, all_inspected=True)) == 0


@pytest.mark.parametrize("position,expected", [(400, 0), (350, 0), (349, 1), (-150, 1), (-151, 2)])
def test_reorders_until_position_reaches_reorder_point(position, expected):
    assert erp.reorders(position, 350, 500) == expected


def test_material_ready_times():
    # 재고 40, 100분에 50개, 300분에 50개 입고 예정
    incoming = [(300, 50), (100, 50)]
    assert erp.material_ready(40, incoming, [30, 30, 30, 50], now=10, lead_min=2880) == \
        [10, 100, 100, 300]                     # 40+50+50 = 140 = 30+30+30+50
    assert erp.material_ready(40, incoming, [30, 30, 30, 60], now=10, lead_min=2880) == \
        [10, 100, 100, 10 + 2880]               # 입고 예정으로도 모자라면 지금 발주한다고 본다
