"""창고 현황(warehouse.py, 결정 0028): 랙 번지 배정, 선입선출, 제품 입·출고(검사장에서 바로 나가는 몫, 여유 재고)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from backend import warehouse as wh
from simulator import config

T0 = datetime(2026, 12, 1, 8, tzinfo=timezone(timedelta(hours=9)))
CFG = config.load()


def ts(h: float) -> datetime:
    return T0 + timedelta(hours=h)


def ledger() -> wh.Ledger:
    return wh.Ledger([wh.Rack("MA", "material", "탄소강 환봉", 2, 2), wh.Rack("PA", "product", "A", 1, 2)])


def test_racks_from_config():
    racks = wh.racks_from(CFG.raw)
    assert {(r.wh, r.item) for r in racks} == ({("material", m) for m in CFG.raw["materials"]}
                                               | {("product", p) for p in CFG.products})
    assert len({r.id for r in racks}) == len(racks)


def test_locations_fill_low_bay_and_level_first_then_floor():
    L = ledger()
    for i in range(5):
        L.material_in(ts(i), f"PO-{i}", "탄소강 환봉", 100)
    assert [L.pallets[f"PO-{i}"].loc for i in range(5)] == ["MA-01-1", "MA-01-2", "MA-02-1", "MA-02-2", "바닥-1"]
    L.material_out(ts(6), "LOT-1", "탄소강 환봉", 100)       # 맨 먼저 들어온 팔레트가 비고 번지가 빈다
    L.material_in(ts(7), "PO-9", "탄소강 환봉", 100)
    assert "PO-0" not in L.pallets and L.pallets["PO-9"].loc == "MA-01-1"


def test_material_out_is_first_in_first_out_across_pallets():
    L = ledger()
    L.material_in(ts(0), "PO-1", "탄소강 환봉", 30)
    L.material_in(ts(1), "PO-2", "탄소강 환봉", 100)
    L.material_out(ts(2), "LOT-1", "탄소강 환봉", 50)
    assert "PO-1" not in L.pallets and L.pallets["PO-2"].qty == 80
    out = [(m.pallet, m.qty, m.frm, m.to) for m in L.moves if m.kind == wh.MAT_OUT]
    assert out == [("PO-1", 30, "MA-01-1", "생산라인"), ("PO-2", 20, "MA-01-2", "생산라인")]
    assert [m.seq for m in L.moves] == [1, 2, 3, 4]


def test_product_ship_uses_own_pallets_then_free_then_direct_from_inspection():
    L = ledger()
    L.product_in(ts(0), "O1-L1", "A", 10, "O1", order_shipped=False)
    L.product_out(ts(1), "O1", "A", 8)                         # 남은 2개는 여유 재고
    assert L.pallets["O1-L1"].qty == 2 and L.pallets["O1-L1"].order_id is None
    L.product_in(ts(2), "O2-L1", "A", 5, "O2", order_shipped=False)
    # O2: 7개. 자기 팔레트 5 + 여유 2 = 7
    L.product_out(ts(3), "O2", "A", 7)
    assert not L.pallets
    # O3: 6개. 창고에는 없고, 검사 중인 LOT에서 지금까지 4 + 다른 LOT 3이 나왔다
    L.product_out(ts(4), "O3", "A", 6, [("O3-L1", 4), ("O3-L2", 3)])
    direct = [(m.pallet, m.qty, m.frm) for m in L.moves if m.note == "검사장에서 바로"]
    assert direct == [("O3-L1", 4, "검사장"), ("O3-L2", 2, "검사장")]
    L.product_in(ts(5), "O3-L1", "A", 4, "O3", order_shipped=True)    # 다 나갔다: 팔레트 없음
    L.product_in(ts(5), "O3-L2", "A", 5, "O3", order_shipped=True)    # 5 - 2 = 3이 여유 재고로
    assert set(L.pallets) == {"O3-L2"} and L.pallets["O3-L2"].qty == 3 and L.pallets["O3-L2"].order_id is None
    shipped = sum(m.qty for m in L.moves if m.kind == wh.PROD_OUT)
    assert shipped == 8 + 7 + 6
    assert L.summary()["product"]["A"] == {"qty": 3, "pallets": 1, "waiting": 0, "free": 3}


# ---- 실제 DB: 과거 데이터 생성으로 며칠 쓴 DB에서 장부가 ERP 재고와 맞는지 ----
@pytest.mark.skipif(not __import__("conftest").ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 시험 건너뜀")
def test_ledger_from_pg_matches_erp_stock():
    import psycopg

    from backend.history import simulate
    from backend.history_main import COLUMNS, DbSink
    from backend.repo import PgRepo
    from conftest import fresh_db
    cfg = CFG
    days = 5
    with fresh_db("factory_test_wh") as url:
        with psycopg.connect(url) as conn:
            sink = DbSink(conn, cfg, "t")
            run = simulate(cfg, days, sinks=[sink], tick_min=10)
            sink.flush()
            with conn.cursor() as cur:
                for table, rows in run.repo.table_rows().items():
                    with cur.copy(f"COPY {table} ({COLUMNS[table]}) FROM STDIN") as cp:
                        for row in rows:
                            cp.write_row(row)
            conn.commit()
        repo = PgRepo(url, last_seq=len(cfg.processes))
        try:
            upto = cfg.factory_time(run.factory.now)
            evs = repo.warehouse_events(None, upto)
            # 둘로 나눠 읽어도(화면이 조금씩 더할 때) 같은 장부
            half = cfg.factory_time(run.factory.now / 2)
            split = repo.warehouse_events(None, half) + repo.warehouse_events(half, upto)
            mat = repo.material_status()
            goods = repo.order_goods()
            shipped_qty = sum(o.qty for o in goods if o.shipped)
            counts = repo.warehouse_counts(upto)
        finally:
            repo.close()
    assert split == evs and Counter(e["k"] for e in evs).keys() == {0, 1, 2, 3}
    L = wh.Ledger(wh.racks_from(cfg.raw), keep_moves=10**6)
    for e in evs:
        L.apply(e)
    assert L.applied == counts   # 기록 수 비교가 맞아야 늦게 적힌 기록을 잡는다(아니면 매번 다시 만든다)
    s = L.summary()
    for m in cfg.raw["materials"]:
        assert s["material"][m]["qty"] == mat[m]["stock"], m
    assert not [m for m in L.moves if m.note == "창고 장부에 없는 수량"]
    assert sum(m.qty for m in L.moves if m.kind == wh.PROD_OUT) == shipped_qty   # 출하 주문마다 수량을 다 채웠다
    assert all(p.qty > 0 for p in L.pallets.values())
    assert len({p.loc for p in L.pallets.values()}) == len(L.pallets)


class _LateRepo:
    """기록이 DB에 늦게 끼어드는 상황: 입고는 입고 예정 시각(지난 시각)으로 적힌다."""

    def __init__(self):
        self.now, self.rows = ts(0), []

    def clock(self):
        return (self.now, 20.0, None)

    def warehouse_events(self, after, upto):
        return sorted((r for r in self.rows if (after is None or r["ts"] > after) and r["ts"] <= upto),
                      key=lambda r: (r["ts"], r["k"], r["ref"]))

    def warehouse_counts(self, upto):
        return [sum(1 for r in self.rows if r["k"] == k and r["ts"] <= upto) for k in range(4)]


def test_view_catches_records_written_late_with_past_time():
    from backend.warehouse_api import WarehouseView
    cfg = config.parse({**CFG.raw})
    repo, view = _LateRepo(), WarehouseView(cfg)
    repo.rows.append({"ts": ts(0), "k": 0, "ref": "PO-1", "item": "탄소강 환봉", "qty": 500, "order_id": None, "extra": None})
    repo.now = ts(5)
    view.update(repo)
    # MES가 나중에(공장 시각 5시간 뒤 읽은 다음) 2시간 시점 입고를 적는다
    repo.rows.append({"ts": ts(2), "k": 0, "ref": "PO-2", "item": "탄소강 환봉", "qty": 300, "order_id": None, "extra": None})
    repo.rows.append({"ts": ts(5.5), "k": 1, "ref": "LOT-1", "item": "탄소강 환봉", "qty": 600, "order_id": "O1", "extra": None})
    repo.now = ts(7)
    view.update(repo)
    L = view.ledger
    assert view.rebuilds == 1 and L.applied == [2, 1, 0, 0]
    assert {p.id: p.qty for p in L.pallets.values()} == {"PO-2": 200}   # 500 + 300 - 600, 먼저 들어온 PO-1부터
    assert not [m for m in L.moves if m.note == "창고 장부에 없는 수량"]
    view.update(repo)   # 바뀐 것이 없으면 다시 만들지 않는다
    assert view.rebuilds == 1
