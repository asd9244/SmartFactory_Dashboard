"""DB 읽기·쓰기. API와 MES는 이 인터페이스만 알고, 테스트에서는 가짜로 바꾼다."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .erp import OrderGoods
from .mes import LotPlan, Order, WorkOrderPlan

# 작업지시 하나의 진행 상황: machine_event에서 계산한다(표에 따로 적지 않아서 어긋날 일이 없다)
_WO_PROGRESS = """
LEFT JOIN LATERAL (
  SELECT min(e.ts) FILTER (WHERE e.event_type = 'wo_start') AS actual_start,
         min(e.ts) FILTER (WHERE e.event_type = 'wo_done')  AS actual_end,
         count(*)  FILTER (WHERE e.event_type = 'part_done') AS produced,
         count(*)  FILTER (WHERE e.event_type = 'part_done' AND (e.data->>'pass')::boolean IS FALSE) AS failed
  FROM machine_event e WHERE e.wo_id = w.wo_id) ev ON true
"""

_WO_COLS = """w.wo_id, w.lot_id, w.seq, w.process, w.machine_id, w.product, w.qty, w.planned_start, w.planned_end,
  w.dispatched_ts, ev.actual_start, ev.actual_end, ev.produced, ev.failed"""


class PgRepo:
    def __init__(self, url: str, last_seq: int) -> None:
        self.pool = ConnectionPool(url, min_size=1, max_size=5, open=True, kwargs={"row_factory": dict_row})
        self.last_seq = last_seq   # 마지막 공정(검사) 순번

    def close(self) -> None:
        self.pool.close()

    def _all(self, sql: str, args: Any = ()) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args: Any = ()) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(sql, args).fetchone()

    # ---- 1일차 ----
    def sensors(self, machine_id, metric, since, limit):
        # 최근 limit건을 가져와 시간 순으로 돌려준다
        sql = ("SELECT ts, value FROM sensor_reading WHERE machine_id = %s AND metric = %s"
               + (" AND ts > %s" if since else "") + " ORDER BY ts DESC LIMIT %s")
        args = (machine_id, metric, since, limit) if since else (machine_id, metric, limit)
        return [(r["ts"], r["value"]) for r in reversed(self._all(sql, args))]

    def clock(self):
        r = self._one("SELECT factory_ts, speed, updated_at FROM sim_clock WHERE id = 1")
        return (r["factory_ts"], r["speed"], r["updated_at"]) if r else None

    def ping(self) -> bool:
        return self._one("SELECT 1 AS ok") == {"ok": 1}

    # ---- ERP·MES 쓰기 ----
    def order_exists(self, order_id: str) -> bool:
        return self._one("SELECT 1 AS x FROM customer_order WHERE order_id = %s", (order_id,)) is not None

    def count_orders_like(self, prefix: str) -> int:
        return self._one("SELECT count(*) AS n FROM customer_order WHERE order_id LIKE %s", (prefix + "%",))["n"]

    def insert_orders(self, orders: list[tuple[Order, int, str]], lots: list[LotPlan],
                      shipped: dict[str, datetime] | None = None) -> None:
        """주문(주문, 재고에서 끌어 쓴 수량, 출처)과 그 LOT(자재 대기 상태)을 한 번에 저장한다."""
        shipped = shipped or {}
        with self.pool.connection() as conn, conn.transaction():
            conn.cursor().executemany(
                "INSERT INTO customer_order (order_id, customer, product, qty, due_ts, created_ts, source, allocated, "
                "shipped_ts) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(o.order_id, o.customer, o.product, o.qty, o.due_ts, o.created_ts, src, alloc, shipped.get(o.order_id))
                 for o, alloc, src in orders])
            self._insert_lots(conn, lots)

    @staticmethod
    def _insert_lots(conn, lots: list[LotPlan]) -> None:
        if lots:
            conn.cursor().executemany(
                "INSERT INTO product_lot (lot_id, order_id, product, qty, created_ts, kind, material) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [(lt.lot_id, lt.order_id, lt.product, lt.qty, lt.created_ts, lt.kind, lt.material) for lt in lots])

    def insert_lots(self, lots: list[LotPlan]) -> None:
        with self.pool.connection() as conn, conn.transaction():
            self._insert_lots(conn, lots)

    def lot_count(self, order_id: str, kind: str) -> int:
        return self._one("SELECT count(*) AS n FROM product_lot WHERE order_id = %s AND kind = %s",
                         (order_id, kind))["n"]

    def order_goods(self) -> list[OrderGoods]:
        """모든 주문의 수량 현황(출하한 주문도: 남은 양품이 여유 재고가 된다). 먼저 들어온 주문부터."""
        rows = self._all("""
SELECT o.order_id, o.product, o.qty, o.allocated, o.shipped_ts IS NOT NULL AS shipped,
       coalesce(sum(i.good), 0)::int AS good,
       coalesce(bool_and(coalesce(i.inspected, 0) >= l.qty), false) AS all_inspected
FROM customer_order o
LEFT JOIN product_lot l USING (order_id)
LEFT JOIN (SELECT lot_id, count(*) AS inspected, count(*) FILTER (WHERE (data->>'pass')::boolean) AS good
           FROM machine_event WHERE event_type = 'part_done' AND data ? 'pass' GROUP BY lot_id) i USING (lot_id)
GROUP BY o.order_id ORDER BY o.created_ts, o.order_id""")
        return [OrderGoods(r["order_id"], r["product"], r["qty"], r["allocated"], r["good"], r["all_inspected"],
                           r["shipped"]) for r in rows]

    def nth_pass_ts(self, order_id: str, n: int) -> datetime | None:
        """이 주문 LOT에서 n번째로 합격한 제품의 검사 시각(출하 시각 계산용)."""
        r = self._one("""
SELECT e.ts FROM machine_event e JOIN product_lot l ON l.lot_id = e.lot_id
WHERE l.order_id = %s AND e.event_type = 'part_done' AND (e.data->>'pass')::boolean
ORDER BY e.ts OFFSET %s LIMIT 1""", (order_id, n - 1))
        return r["ts"] if r else None

    def ship(self, order_id: str, ts: datetime) -> None:
        with self.pool.connection() as conn:
            conn.execute("UPDATE customer_order SET shipped_ts = %s WHERE order_id = %s AND shipped_ts IS NULL",
                         (ts, order_id))

    def allocate(self, order_id: str, add: int) -> None:
        with self.pool.connection() as conn:
            conn.execute("UPDATE customer_order SET allocated = allocated + %s WHERE order_id = %s", (add, order_id))

    # 자재
    def ensure_purchase(self, po_id: str, material: str, qty: int, ordered: datetime, due: datetime,
                        received: datetime | None = None) -> None:
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO purchase_order (po_id, material, qty, ordered_ts, due_ts, received_ts) "
                         "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (po_id) DO NOTHING",
                         (po_id, material, qty, ordered, due, received))

    def count_purchases(self, material: str) -> int:
        return self._one("SELECT count(*) AS n FROM purchase_order WHERE material = %s", (material,))["n"]

    def receive_due(self, now: datetime) -> int:
        """입고 예정 시각이 지난 발주를 입고 처리한다(입고 시각 = 예정 시각)."""
        with self.pool.connection() as conn:
            return conn.execute("UPDATE purchase_order SET received_ts = due_ts "
                                "WHERE received_ts IS NULL AND due_ts <= %s", (now,)).rowcount

    def material_status(self) -> dict[str, dict]:
        """자재별 재고(입고 - 내준 것), 입고 예정, 자재 대기 LOT 수량."""
        out: dict[str, dict] = {}
        for r in self._all("SELECT material, coalesce(sum(qty) FILTER (WHERE received_ts IS NOT NULL), 0)::int AS received, "
                           "coalesce(sum(qty) FILTER (WHERE received_ts IS NULL), 0)::int AS on_order "
                           "FROM purchase_order GROUP BY material"):
            out[r["material"]] = {"received": r["received"], "on_order": r["on_order"], "issued": 0, "waiting": 0,
                                  "incoming": []}
        for r in self._all("SELECT material, coalesce(sum(qty) FILTER (WHERE issued_ts IS NOT NULL), 0)::int AS issued, "
                           "coalesce(sum(qty) FILTER (WHERE issued_ts IS NULL), 0)::int AS waiting "
                           "FROM product_lot GROUP BY material"):
            d = out.setdefault(r["material"], {"received": 0, "on_order": 0, "incoming": []})
            d["issued"], d["waiting"] = r["issued"], r["waiting"]
        for r in self._all("SELECT material, due_ts, qty FROM purchase_order WHERE received_ts IS NULL ORDER BY due_ts"):
            out[r["material"]]["incoming"].append((r["due_ts"], r["qty"]))
        for d in out.values():
            d.setdefault("issued", 0)
            d.setdefault("waiting", 0)
            d["stock"] = d["received"] - d["issued"]
        return out

    def receipts(self, material: str) -> list[tuple[str, int]]:
        return [(r["po_id"], r["qty"]) for r in self._all(
            "SELECT po_id, qty FROM purchase_order WHERE material = %s AND received_ts IS NOT NULL "
            "ORDER BY received_ts, po_id", (material,))]

    def purchases(self, limit: int) -> list[dict]:
        return self._all("SELECT * FROM purchase_order ORDER BY ordered_ts DESC, po_id DESC LIMIT %s", (limit,))

    def waiting_lots(self) -> list[LotPlan]:
        rows = self._all("SELECT * FROM product_lot WHERE issued_ts IS NULL ORDER BY created_ts, lot_id")
        return [LotPlan(r["lot_id"], r["order_id"], r["product"], r["qty"], "", r["created_ts"], r["kind"],
                        r["material"]) for r in rows]

    def issue(self, lot_id: str, material_lot: str, ts: datetime, wos: list[WorkOrderPlan]) -> None:
        """자재를 내주고 작업지시를 만든다(한 번에)."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE product_lot SET issued_ts = %s, material_lot = %s WHERE lot_id = %s",
                         (ts, material_lot, lot_id))
            conn.cursor().executemany(
                "INSERT INTO work_order (wo_id, lot_id, seq, process, machine_id, product, qty, planned_start, "
                "planned_end, created_ts) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(w.wo_id, w.lot_id, w.seq, w.process, w.machine_id, w.product, w.qty, w.planned_start,
                  w.planned_end, w.created_ts) for w in wos])

    def undispatched(self, limit: int = 500) -> list[tuple[WorkOrderPlan, str]]:
        rows = self._all(
            "SELECT w.*, l.material_lot FROM work_order w JOIN product_lot l USING (lot_id) "
            "WHERE w.dispatched_ts IS NULL ORDER BY w.created_ts, w.lot_id, w.seq LIMIT %s", (limit,))
        return [(WorkOrderPlan(r["wo_id"], r["lot_id"], r["seq"], r["process"], r["machine_id"], r["product"],
                               r["qty"], r["planned_start"], r["planned_end"], r["created_ts"]), r["material_lot"])
                for r in rows]

    def mark_dispatched(self, wo_id: str, ts: datetime, received: bool = False) -> None:
        """received=True: 공장에 바로 넣어 받은 것이 확실할 때(과거 데이터 생성). 결정 0033"""
        with self.pool.connection() as conn:
            conn.execute("UPDATE work_order SET dispatched_ts = %s, received_ts = %s WHERE wo_id = %s",
                         (ts, ts if received else None, wo_id))

    def unreceived(self, limit: int = 500) -> list[tuple[WorkOrderPlan, str]]:
        """하달했는데 시뮬레이터가 받았다고 알려 오지 않은 작업지시(결정 0033)."""
        rows = self._all(
            "SELECT w.*, l.material_lot FROM work_order w JOIN product_lot l USING (lot_id) "
            "WHERE w.dispatched_ts IS NOT NULL AND w.received_ts IS NULL "
            "ORDER BY w.dispatched_ts, w.lot_id, w.seq LIMIT %s", (limit,))
        return [(WorkOrderPlan(r["wo_id"], r["lot_id"], r["seq"], r["process"], r["machine_id"], r["product"],
                               r["qty"], r["planned_start"], r["planned_end"], r["created_ts"]), r["material_lot"])
                for r in rows]

    def mark_received(self, wo_ids: list[str], ts: datetime) -> None:
        with self.pool.connection() as conn:
            conn.execute("UPDATE work_order SET received_ts = %s WHERE wo_id = ANY(%s) AND received_ts IS NULL "
                         "AND dispatched_ts IS NOT NULL", (ts, list(wo_ids)))

    # ---- 스케줄(5일차) ----
    def update_plan(self, rows: list[tuple[str, str, datetime, datetime]]) -> None:
        """아직 보내지 않은 작업지시의 설비와 계획 시각을 바꾼다."""
        if not rows:
            return
        with self.pool.connection() as conn, conn.transaction():
            conn.cursor().executemany(
                "UPDATE work_order SET machine_id = %s, planned_start = %s, planned_end = %s "
                "WHERE wo_id = %s AND dispatched_ts IS NULL", [(m, a, b, w) for w, m, a, b in rows])

    def insert_schedule_run(self, run: dict) -> None:
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO schedule_run (ts, trigger, method, status, n_ops, tardy_min, setup_min, objective, "
                         "items) VALUES (%(ts)s, %(trigger)s, %(method)s, %(status)s, %(n_ops)s, %(tardy_min)s, "
                         "%(setup_min)s, %(objective)s, %(items)s)", {**run, "items": Jsonb(run["items"])})

    def schedule_runs(self, limit: int) -> list[dict]:
        return self._all("SELECT * FROM schedule_run ORDER BY run_id DESC LIMIT %s", (limit,))

    def gantt_wos(self, since: datetime) -> list[dict]:
        """계획 끝이 since 뒤이거나 아직 안 끝난 작업지시: 계획 시각, 실제 시작·끝, 주문 납기."""
        return self._all("""
SELECT w.wo_id, w.lot_id, l.order_id, w.seq, w.machine_id, w.product, w.qty, w.planned_start, w.planned_end,
       w.dispatched_ts, o.due_ts, ev.started_ts, ev.done_ts
FROM work_order w JOIN product_lot l USING (lot_id) JOIN customer_order o ON o.order_id = l.order_id
LEFT JOIN LATERAL (
  SELECT min(e.ts) FILTER (WHERE e.event_type = 'wo_start') AS started_ts,
         min(e.ts) FILTER (WHERE e.event_type = 'wo_done') AS done_ts
  FROM machine_event e WHERE e.wo_id = w.wo_id) ev ON true
WHERE w.planned_end >= %s OR w.created_ts >= %s - interval '7 days'
ORDER BY w.machine_id, w.planned_start""", (since, since))

    # ---- 생산 흐름 화면 ----
    @staticmethod
    def _flow_where(since: datetime | None, order_id: str | None) -> tuple[str, tuple]:
        """주문 ID를 주면 그 주문만, 아니면 출하 전 주문과 since 뒤에 들어오거나 출하한 주문."""
        if order_id is not None:
            return "o.order_id = %s", (order_id,)
        return "(o.shipped_ts IS NULL OR o.shipped_ts >= %s OR o.created_ts >= %s)", (since, since)

    def flow_orders(self, since: datetime | None, order_id: str | None = None) -> list[dict]:
        w, a = self._flow_where(since, order_id)
        return self._all(f"SELECT o.* FROM customer_order o WHERE {w} ORDER BY o.created_ts, o.order_id", a)

    def flow_lots(self, since: datetime | None, order_id: str | None = None) -> list[dict]:
        w, a = self._flow_where(since, order_id)
        return self._all(f"SELECT l.* FROM product_lot l JOIN customer_order o USING (order_id) WHERE {w} "
                         "ORDER BY l.created_ts, l.lot_id", a)

    def flow_wos(self, since: datetime | None, order_id: str | None = None) -> list[dict]:
        """flow_lots의 작업지시: 계획, 실제 시작·끝, 합격·불량 수."""
        return self._all("""
SELECT w.wo_id, w.lot_id, w.seq, w.process, w.machine_id, w.product, w.qty, w.planned_start, w.planned_end,
       w.dispatched_ts, ev.started_ts, ev.done_ts, ev.produced, ev.good, ev.bad
FROM work_order w JOIN product_lot l USING (lot_id) JOIN customer_order o ON o.order_id = l.order_id
LEFT JOIN LATERAL (
  SELECT min(e.ts) FILTER (WHERE e.event_type = 'wo_start') AS started_ts,
         min(e.ts) FILTER (WHERE e.event_type = 'wo_done') AS done_ts,
         count(*) FILTER (WHERE e.event_type = 'part_done') AS produced,
         count(*) FILTER (WHERE e.event_type = 'part_done' AND (e.data->>'pass')::boolean) AS good,
         count(*) FILTER (WHERE e.event_type = 'part_done' AND (e.data->>'pass')::boolean IS FALSE) AS bad
  FROM machine_event e WHERE e.wo_id = w.wo_id) ev ON true
WHERE """ + self._flow_where(since, order_id)[0] + " ORDER BY w.lot_id, w.seq", self._flow_where(since, order_id)[1])

    def setup_minutes(self, wo_ids: list[str]) -> dict[str, float]:
        """작업지시마다 셋업에 든 분(셋업 상태가 시작된 뒤 다음 상태로 바뀔 때까지). 셋업이 없으면 빠진다."""
        if not wo_ids:
            return {}
        rows = self._all("""
SELECT s.wo_id, extract(epoch FROM (nx.ts - s.ts)) / 60 AS minutes
FROM (SELECT DISTINCT ON (data->>'wo_id') data->>'wo_id' AS wo_id, machine_id, ts FROM machine_event
      WHERE event_type = 'state' AND data->>'state' = 'SETUP' AND data->>'wo_id' = ANY(%s)
      ORDER BY data->>'wo_id', ts) s
JOIN LATERAL (SELECT e.ts FROM machine_event e WHERE e.machine_id = s.machine_id AND e.event_type = 'state'
              AND e.ts > s.ts AND e.data->>'state' <> 'SETUP' ORDER BY e.ts LIMIT 1) nx ON true""", (wo_ids,))
        return {r["wo_id"]: float(r["minutes"]) for r in rows}

    # ---- MES 읽기 ----
    def work_orders(self, limit: int, machine_id: str | None = None, lot_id: str | None = None) -> list[dict]:
        where, args = [], []
        if machine_id:
            where.append("w.machine_id = %s")
            args.append(machine_id)
        if lot_id:
            where.append("w.lot_id = %s")
            args.append(lot_id)
        sql = (f"SELECT {_WO_COLS} FROM work_order w {_WO_PROGRESS} "
               + (f"WHERE {' AND '.join(where)} " if where else "")
               + "ORDER BY w.planned_start DESC, w.seq DESC LIMIT %s")
        return self._all(sql, (*args, limit))

    def lots(self, limit: int, lot_id: str | None = None) -> list[dict]:
        sql = """
SELECT l.lot_id, l.order_id, l.product, l.qty, l.material_lot, l.created_ts, o.customer, o.due_ts,
       ev.steps_done, ev.inspected, ev.failed, ev.started, ev.finished
FROM product_lot l JOIN customer_order o USING (order_id)
LEFT JOIN LATERAL (
  SELECT count(*) FILTER (WHERE e.event_type = 'wo_done') AS steps_done,
         count(*) FILTER (WHERE e.event_type = 'part_done' AND e.data ? 'pass') AS inspected,
         count(*) FILTER (WHERE e.event_type = 'part_done' AND (e.data->>'pass')::boolean IS FALSE) AS failed,
         min(e.ts) FILTER (WHERE e.event_type = 'wo_start') AS started,
         max(e.ts) FILTER (WHERE e.event_type = 'wo_done' AND (e.data->>'seq')::int = %s) AS finished
  FROM machine_event e WHERE e.lot_id = l.lot_id) ev ON true
""" + ("WHERE l.lot_id = %s " if lot_id else "") + "ORDER BY l.created_ts DESC, l.lot_id LIMIT %s"
        args = (self.last_seq, lot_id, limit) if lot_id else (self.last_seq, limit)
        return self._all(sql, args)

    def failed_pieces(self, lot_id: str) -> list[dict]:
        return self._all(
            "SELECT ts, (data->>'piece')::int AS piece, (data->>'diameter')::float AS diameter "
            "FROM machine_event WHERE lot_id = %s AND event_type = 'part_done' "
            "AND (data->>'pass')::boolean IS FALSE ORDER BY piece", (lot_id,))

    def machine_states(self) -> list[dict]:
        return self._all(
            "SELECT DISTINCT ON (machine_id) machine_id, ts, data->>'state' AS state, data->>'wo_id' AS wo_id, "
            "data->>'cause' AS cause "
            "FROM machine_event WHERE event_type = 'state' ORDER BY machine_id, ts DESC")

    def open_work_orders(self) -> dict[str, int]:
        """설비마다 아직 끝나지 않은 작업지시 수."""
        rows = self._all(
            "SELECT w.machine_id, count(*) AS n FROM work_order w WHERE NOT EXISTS ("
            "SELECT 1 FROM machine_event e WHERE e.wo_id = w.wo_id AND e.event_type = 'wo_done') GROUP BY 1")
        return {r["machine_id"]: r["n"] for r in rows}

    # ---- 납기 예측 재료 ----
    def machines_now(self) -> list[dict]:
        """설비별 마지막 상태(시작 시각, 고장 원인)와 마지막으로 시작한 작업지시의 제품."""
        return self._all("""
SELECT s.machine_id, s.ts, s.state, s.cause, p.product
FROM (SELECT DISTINCT ON (machine_id) machine_id, ts, data->>'state' AS state, data->>'cause' AS cause
      FROM machine_event WHERE event_type = 'state' ORDER BY machine_id, ts DESC) s
LEFT JOIN (SELECT DISTINCT ON (e.machine_id) e.machine_id, w.product FROM machine_event e
           JOIN work_order w ON w.wo_id = e.wo_id WHERE e.event_type = 'wo_start'
           ORDER BY e.machine_id, e.ts DESC) p USING (machine_id)""")

    def open_wos(self) -> list[dict]:
        """끝나지 않은 작업지시와 진행, 앞 공정이 끝난 시각. 보낸 것은 하달 순서, 안 보낸 것은 계획 시작 순서."""
        return self._all("""
SELECT w.wo_id, w.lot_id, w.seq, w.process, w.machine_id, w.product, w.qty, l.issued_ts, o.due_ts,
       w.dispatched_ts IS NOT NULL AS dispatched, w.planned_start,
       ev.produced, ev.started, prev.done_ts AS prev_done
FROM work_order w JOIN product_lot l USING (lot_id) JOIN customer_order o ON o.order_id = l.order_id
LEFT JOIN LATERAL (
  SELECT count(*) FILTER (WHERE e.event_type = 'part_done') AS produced,
         coalesce(bool_or(e.event_type = 'wo_start'), false) AS started,
         coalesce(bool_or(e.event_type = 'wo_done'), false) AS done
  FROM machine_event e WHERE e.wo_id = w.wo_id) ev ON true
LEFT JOIN LATERAL (
  SELECT min(e.ts) AS done_ts FROM machine_event e
  WHERE e.wo_id = w.lot_id || '-' || (w.seq - 1) AND e.event_type = 'wo_done') prev ON true
WHERE NOT ev.done
ORDER BY w.dispatched_ts IS NULL, w.dispatched_ts, CASE WHEN w.dispatched_ts IS NULL THEN w.planned_start END,
         w.created_ts, w.lot_id, w.seq""")

    def open_order_lots(self) -> list[dict]:
        """출하 전 주문의 LOT: 자재를 내줬는지, 검사를 모두 마쳤는지와 그 시각."""
        return self._all("""
SELECT l.lot_id, l.order_id, l.product, l.qty, l.material, l.issued_ts, l.created_ts,
       coalesce(i.inspected, 0) AS inspected, i.last_ts
FROM product_lot l JOIN customer_order o USING (order_id)
LEFT JOIN (SELECT lot_id, count(*) AS inspected, max(ts) AS last_ts FROM machine_event
           WHERE event_type = 'part_done' AND data ? 'pass' GROUP BY lot_id) i USING (lot_id)
WHERE o.shipped_ts IS NULL ORDER BY l.created_ts, l.lot_id""")

    # ---- ERP 화면 ----
    def orders(self, limit: int) -> list[dict]:
        return self._all("""
SELECT o.*, coalesce(g.good, 0)::int AS good, coalesce(g.inspected, 0)::int AS inspected,
       coalesce(g.make_qty, 0)::int AS make_qty,
       coalesce(g.lots, 0) AS lots, coalesce(g.waiting_lots, 0) AS waiting_lots
FROM customer_order o
LEFT JOIN (
  SELECT l.order_id, sum(l.qty) AS make_qty, count(*) AS lots, count(*) FILTER (WHERE l.issued_ts IS NULL) AS waiting_lots,
         sum(i.good) AS good, sum(i.inspected) AS inspected
  FROM product_lot l
  LEFT JOIN (SELECT lot_id, count(*) AS inspected, count(*) FILTER (WHERE (data->>'pass')::boolean) AS good
             FROM machine_event WHERE event_type = 'part_done' AND data ? 'pass' GROUP BY lot_id) i USING (lot_id)
  GROUP BY l.order_id) g USING (order_id)
ORDER BY o.created_ts DESC, o.order_id DESC LIMIT %s""", (limit,))

    def kpi_counts(self, t0: datetime, t1: datetime, last_seq: int) -> dict:
        """(t0, t1] 동안: 계획상 검사가 끝나야 하는 수량, 검사한 수, 합격 수, 출하 주문 수와 납기 안 출하 수."""
        plan = self._one("SELECT coalesce(sum(qty), 0)::int AS n FROM work_order WHERE seq = %s AND planned_end > %s "
                         "AND planned_end <= %s", (last_seq, t0, t1))["n"]
        q = self._one("SELECT count(*) AS inspected, count(*) FILTER (WHERE (data->>'pass')::boolean) AS good "
                      "FROM machine_event WHERE event_type = 'part_done' AND data ? 'pass' AND ts > %s AND ts <= %s",
                      (t0, t1))
        s = self._one("SELECT count(*) AS shipped, count(*) FILTER (WHERE shipped_ts <= due_ts) AS on_time "
                      "FROM customer_order WHERE shipped_ts > %s AND shipped_ts <= %s", (t0, t1))
        return {"planned": plan, **q, **s}

    def lot_costs(self, t0: datetime, t1: datetime) -> list[dict]:
        """(t0, t1]에 검사를 모두 마친 LOT마다 설비별 가공·셋업 시간(분)과 합격 수.
        가공 시간 = 제품마다 가공한 시간(cycle_min)의 합, 셋업 시간 = 그 작업지시의 SETUP 상태 구간."""
        return self._all("""
WITH done AS (
  SELECT l.lot_id, l.product, l.qty, l.material,
         count(*) FILTER (WHERE (e.data->>'pass')::boolean) AS good, max(e.ts) AS finished
  FROM product_lot l JOIN machine_event e ON e.lot_id = l.lot_id AND e.event_type = 'part_done' AND e.data ? 'pass'
  GROUP BY l.lot_id HAVING count(*) >= l.qty AND max(e.ts) > %s AND max(e.ts) <= %s),
run AS (
  SELECT e.lot_id, e.machine_id, sum((e.data->>'cycle_min')::float) AS minutes
  FROM machine_event e JOIN done USING (lot_id) WHERE e.event_type = 'part_done' GROUP BY 1, 2),
seg AS (
  SELECT machine_id, data->>'state' AS state, data->>'wo_id' AS wo_id, ts,
         lead(ts) OVER (PARTITION BY machine_id ORDER BY ts) AS next_ts
  FROM machine_event WHERE event_type = 'state'
    AND ts >= (SELECT min(created_ts) FROM product_lot WHERE lot_id IN (SELECT lot_id FROM done))),
setup AS (
  SELECT w.lot_id, seg.machine_id, sum(extract(epoch FROM seg.next_ts - seg.ts)) / 60 AS minutes
  FROM seg JOIN work_order w ON w.wo_id = seg.wo_id JOIN done USING (lot_id)
  WHERE seg.state = 'SETUP' AND seg.next_ts IS NOT NULL GROUP BY 1, 2)
SELECT done.lot_id, done.product, done.qty, done.material, done.good, done.finished,
       coalesce((SELECT jsonb_object_agg(machine_id, minutes) FROM run WHERE run.lot_id = done.lot_id), '{}') AS run_min,
       coalesce((SELECT jsonb_object_agg(machine_id, minutes) FROM setup WHERE setup.lot_id = done.lot_id), '{}') AS setup_min
FROM done ORDER BY done.finished""", (t0, t1))

    def recent_breakdowns(self, since: datetime) -> list[dict]:
        return self._all("SELECT ts, machine_id, event_type, data FROM machine_event "
                         "WHERE event_type IN ('breakdown', 'repaired') AND ts > %s ORDER BY ts DESC", (since,))

    # ---- OEE 재료 ----
    def state_changes(self, t0: datetime, t1: datetime) -> tuple[dict[str, str], list[dict]]:
        """t0 직전 설비별 상태와, (t0, t1] 안의 상태 변화."""
        before = self._all(
            "SELECT DISTINCT ON (machine_id) machine_id, data->>'state' AS state FROM machine_event "
            "WHERE event_type = 'state' AND ts <= %s ORDER BY machine_id, ts DESC", (t0,))
        changes = self._all(
            "SELECT machine_id, ts, data->>'state' AS state FROM machine_event "
            "WHERE event_type = 'state' AND ts > %s AND ts <= %s ORDER BY ts", (t0, t1))
        return {r["machine_id"]: r["state"] for r in before}, changes

    def produced(self, t0: datetime, t1: datetime) -> list[dict]:
        return self._all(
            "SELECT machine_id, data->>'product' AS product, count(*) AS n FROM machine_event "
            "WHERE event_type = 'part_done' AND ts > %s AND ts <= %s GROUP BY 1, 2", (t0, t1))

    def quality(self, t0: datetime, t1: datetime, inspect_machines: list[str]) -> list[dict]:
        """(t0, t1]에 각 설비가 만든 제품 중 검사를 마친 수와 합격 수(검사 시각은 구간 밖이어도 된다)."""
        return self._all("""
SELECT pd.machine_id, count(q.*) AS inspected,
       count(q.*) FILTER (WHERE (q.data->>'pass')::boolean) AS good
FROM machine_event pd
JOIN machine_event q ON q.lot_id = pd.lot_id AND q.event_type = 'part_done'
     AND q.machine_id = ANY(%s) AND (q.data->>'piece') = (pd.data->>'piece')
WHERE pd.event_type = 'part_done' AND pd.ts > %s AND pd.ts <= %s
GROUP BY pd.machine_id""", (inspect_machines, t0, t1))

    # ---- 예지보전(4일차) ----
    def pdm_start_points(self) -> list[dict]:
        """설비별 마지막 공구 교체, 마지막 부품 교체(베어링·냉각 수리 또는 계획 보전), 첫 이벤트 시각.
        실시간 점수 계산을 다시 시작할 때 특징(공구 교체 뒤 개수, 교체 뒤 가공 시간)을 맞게 세려면 여기부터 읽어야 한다."""
        return self._all("""
SELECT machine_id,
       max(ts) FILTER (WHERE event_type = 'tool_change') AS tool,
       max(ts) FILTER (WHERE (event_type = 'repaired' AND data->>'cause' IN ('bearing', 'cooling'))
                          OR event_type = 'maintained') AS replaced,
       min(ts) AS first
FROM machine_event GROUP BY machine_id""")

    def pdm_last_score_ts(self) -> datetime | None:
        r = self._one("SELECT max(ts) AS ts FROM pdm_score")
        return r["ts"] if r else None

    def pdm_feed(self, t0: datetime, t1: datetime) -> tuple[list[tuple], list[tuple]]:
        """(t0, t1]의 1분 요약 센서 값과 특징에 쓰는 이벤트. 시각 순."""
        with self.pool.connection() as conn:
            readings = conn.execute(
                "SELECT ts, machine_id, metric, value FROM sensor_reading WHERE ts > %s AND ts <= %s "
                "AND metric <> 'diameter' ORDER BY ts", (t0, t1)).fetchall()
            events = conn.execute(
                "SELECT ts, machine_id, event_type, data FROM machine_event WHERE ts > %s AND ts <= %s "
                "AND event_type IN ('wo_start', 'part_done', 'tool_change', 'breakdown', 'repaired', "
                "'maintenance', 'maintained') ORDER BY ts", (t0, t1)).fetchall()
        return ([(r["ts"], r["machine_id"], r["metric"], r["value"]) for r in readings],
                [(r["ts"], r["machine_id"], r["event_type"], r["data"]) for r in events])

    def insert_scores(self, rows: list[tuple], columns: str) -> None:
        if not rows:
            return
        n = len(columns.split(","))
        with self.pool.connection() as conn:
            conn.cursor().executemany(
                f"INSERT INTO pdm_score ({columns}) VALUES ({', '.join(['%s'] * n)}) "
                "ON CONFLICT (machine_id, ts) DO NOTHING", rows)

    def pdm_latest(self) -> list[dict]:
        return self._all("SELECT DISTINCT ON (machine_id) * FROM pdm_score ORDER BY machine_id, ts DESC")

    def pdm_scores(self, machine_id: str, since: datetime) -> list[dict]:
        return self._all("SELECT * FROM pdm_score WHERE machine_id = %s AND ts > %s ORDER BY ts", (machine_id, since))

    def pdm_alarm_rises(self, machine_id: str, since: datetime) -> list[dict]:
        """경보 단계가 올라간 때(정상 -> 주의, -> 경고). 단계별로 처음 올라간 시각만."""
        return self._all("""
SELECT ts, level, prev, cause, rul_run_h, rul_cal_h, top_metric, top_resid, top_thr, product FROM (
  SELECT *, lag(level, 1, 0::smallint) OVER (ORDER BY ts) AS prev FROM pdm_score WHERE machine_id = %s) s
WHERE level > prev AND ts > %s ORDER BY ts DESC""", (machine_id, since))

    def machine_fault_events(self, machine_id: str, since: datetime) -> list[dict]:
        return self._all(
            "SELECT ts, event_type, data FROM machine_event WHERE machine_id = %s AND ts > %s "
            "AND event_type IN ('breakdown', 'repaired', 'maintenance', 'maintained') ORDER BY ts DESC",
            (machine_id, since))

    def machine_state_changes(self, machine_id: str, t0: datetime, t1: datetime) -> tuple[str | None, list[dict]]:
        before = self._one(
            "SELECT data->>'state' AS state FROM machine_event WHERE machine_id = %s AND event_type = 'state' "
            "AND ts <= %s ORDER BY ts DESC LIMIT 1", (machine_id, t0))
        changes = self._all(
            "SELECT ts, data->>'state' AS state FROM machine_event WHERE machine_id = %s AND event_type = 'state' "
            "AND ts > %s AND ts <= %s ORDER BY ts", (machine_id, t0, t1))
        return (before["state"] if before else None), changes

    # ---- 디지털 트윈(6일차, 결정 0025) ----
    def twin_rows(self, cut: datetime) -> dict:
        """cut(공장 시각)까지의 ERP·MES 표와 이벤트에서 센 진행 상황. 트윈의 메모리 저장소(MemRepo)에 싣는다.
        이벤트는 cut 전(<)까지: 시뮬레이터 요약은 cut 시각의 사건을 아직 처리하기 전 상태다."""
        with self.pool.connection() as conn:
            conn.row_factory = dict_row
            q = lambda sql, a=(): conn.execute(sql, a).fetchall()   # noqa: E731
            return {
                "orders": q("SELECT * FROM customer_order WHERE created_ts <= %s", (cut,)),
                "purchases": q("SELECT * FROM purchase_order WHERE ordered_ts <= %s", (cut,)),
                "lots": q("SELECT * FROM product_lot WHERE created_ts <= %s", (cut,)),
                "wos": q("SELECT * FROM work_order WHERE created_ts <= %s", (cut,)),
                "wo_prog": q("""
SELECT wo_id, count(*) FILTER (WHERE event_type = 'part_done') AS produced,
       bool_or(event_type = 'wo_start') AS started, min(ts) FILTER (WHERE event_type = 'wo_done') AS done_ts
FROM machine_event WHERE wo_id IS NOT NULL AND ts < %s AND event_type IN ('part_done', 'wo_start', 'wo_done')
GROUP BY wo_id""", (cut,)),
                "lot_insp": q("""
SELECT lot_id, count(*) AS n, count(*) FILTER (WHERE (data->>'pass')::boolean) AS good, max(ts) AS last_ts
FROM machine_event WHERE event_type = 'part_done' AND data ? 'pass' AND ts < %s GROUP BY lot_id""", (cut,)),
                "pass_ts": q("""
SELECT l.order_id, e.ts FROM machine_event e JOIN product_lot l USING (lot_id)
JOIN customer_order o ON o.order_id = l.order_id
WHERE e.event_type = 'part_done' AND (e.data->>'pass')::boolean AND e.ts < %s
  AND (o.shipped_ts IS NULL OR o.shipped_ts > %s)""", (cut, cut)),
                "states": q("""
SELECT DISTINCT ON (machine_id) machine_id, ts, data->>'state' AS state, data->>'cause' AS cause
FROM machine_event WHERE event_type = 'state' AND ts < %s ORDER BY machine_id, ts DESC""", (cut,)),
                "products": q("""
SELECT DISTINCT ON (e.machine_id) e.machine_id, w.product FROM machine_event e JOIN work_order w USING (wo_id)
WHERE e.event_type = 'wo_start' AND e.ts < %s ORDER BY e.machine_id, e.ts DESC""", (cut,)),
                # 예방보전 시간계: 설비·부품별 마지막 교체(없으면 첫 이벤트) 뒤 상태 변화
                "replaced": q("""
SELECT machine_id, min(ts) AS first,
       max(ts) FILTER (WHERE (event_type = 'repaired' AND data->>'cause' = 'bearing')
                          OR (event_type = 'maintained' AND data->>'kind' = 'bearing')) AS bearing,
       max(ts) FILTER (WHERE (event_type = 'repaired' AND data->>'cause' = 'cooling')
                          OR (event_type = 'maintained' AND data->>'kind' = 'cooling')) AS cooling
FROM machine_event WHERE ts < %s GROUP BY machine_id""", (cut,)),
            }

    def reserved_stock(self) -> dict[str, int]:
        """출하 전 주문에 배정한 완제품 재고(제품별). 창고에는 아직 여유 재고 팔레트로 있다."""
        return {r["product"]: int(r["n"]) for r in self._all(
            "SELECT product, sum(allocated) AS n FROM customer_order WHERE shipped_ts IS NULL AND allocated > 0 "
            "GROUP BY product")}

    def errors(self, limit: int, service: str | None = None, min_level: str | None = None) -> list[dict]:
        """오류 기록(error_log), 최근 것부터. min_level: WARNING이면 전부, ERROR면 ERROR·CRITICAL."""
        levels = {"WARNING": ("WARNING", "ERROR", "CRITICAL"), "ERROR": ("ERROR", "CRITICAL"), "CRITICAL": ("CRITICAL",)}
        w, a = ["true"], []
        if service:
            w.append("service = %s")
            a.append(service)
        if min_level:
            w.append("level = ANY(%s)")
            a.append(list(levels.get(min_level, (min_level,))))
        return self._all(f"SELECT * FROM error_log WHERE {' AND '.join(w)} ORDER BY real_ts DESC, id DESC LIMIT %s",
                         (*a, limit))

    def error_counts(self, hours: float) -> list[dict]:
        """현실 시각 최근 hours시간의 서비스·수준별 건수(참은 반복 포함)."""
        return self._all("SELECT service, level, count(*) + coalesce(sum(repeat), 0) AS n FROM error_log "
                         "WHERE real_ts > now() - %s * interval '1 hour' GROUP BY service, level ORDER BY service, level",
                         (hours,))

    def warehouse_counts(self, upto: datetime) -> list[int]:
        """upto까지의 창고 기록 수(k 순서). 늦게 적힌 기록(입고 시각 = 입고 예정 시각처럼 지난 시각으로 적는 것)을
        놓쳤는지 보는 데 쓴다."""
        r = self._all("""
SELECT (SELECT count(*) FROM purchase_order WHERE received_ts <= %(hi)s) AS a,
       (SELECT count(*) FROM product_lot WHERE issued_ts <= %(hi)s) AS b,
       (SELECT count(DISTINCT lot_id) FROM machine_event WHERE event_type = 'wo_done' AND (data->>'seq')::int = %(last)s
          AND ts <= %(hi)s) AS c,
       (SELECT count(*) FROM customer_order WHERE shipped_ts <= %(hi)s) AS d""", {"hi": upto, "last": self.last_seq})[0]
        return [int(r["a"]), int(r["b"]), int(r["c"]), int(r["d"])]

    def warehouse_events(self, after: datetime | None, upto: datetime) -> list[dict]:
        """창고 장부(warehouse.py)에 넣을 기록, (after, upto] 구간, 시각 순. k: 0 자재 입고, 1 자재 출고, 2 제품 입고, 3 제품 출고.
        제품 입고: 검사(마지막 공정)를 마친 LOT과 양품 수, 그때 주문이 이미 출하됐는지.
        제품 출고: 출하 시각에 아직 검사를 마치지 않은 이 주문의 LOT과 그때까지의 양품 수(검사장에서 바로 나가는 몫)."""
        lo = after or datetime(1970, 1, 1, tzinfo=upto.tzinfo)
        return self._all("""
SELECT received_ts AS ts, 0 AS k, po_id AS ref, material AS item, qty, NULL AS order_id, NULL::jsonb AS extra
FROM purchase_order WHERE received_ts > %(lo)s AND received_ts <= %(hi)s
UNION ALL
SELECT issued_ts, 1, lot_id, material, qty, order_id, NULL FROM product_lot WHERE issued_ts > %(lo)s AND issued_ts <= %(hi)s
UNION ALL
SELECT d.ts, 2, l.lot_id, l.product, l.qty, l.order_id,
       jsonb_build_object('good', (SELECT count(*) FROM machine_event p WHERE p.lot_id = l.lot_id
                                     AND p.event_type = 'part_done' AND (p.data->>'pass')::boolean),
                          'shipped', o.shipped_ts IS NOT NULL AND o.shipped_ts < d.ts)
FROM (SELECT lot_id, min(ts) AS ts FROM machine_event WHERE event_type = 'wo_done' AND (data->>'seq')::int = %(last)s
        AND ts > %(lo)s AND ts <= %(hi)s GROUP BY lot_id) d
JOIN product_lot l USING (lot_id) JOIN customer_order o ON o.order_id = l.order_id
UNION ALL
SELECT o.shipped_ts, 3, o.order_id, o.product, o.qty, o.order_id,
       coalesce((SELECT jsonb_agg(jsonb_build_array(l.lot_id, g.n) ORDER BY l.lot_id)
                 FROM product_lot l
                 CROSS JOIN LATERAL (SELECT count(*) AS n FROM machine_event p WHERE p.lot_id = l.lot_id
                     AND p.event_type = 'part_done' AND (p.data->>'pass')::boolean AND p.ts <= o.shipped_ts) g
                 WHERE l.order_id = o.order_id AND g.n > 0 AND NOT EXISTS (
                     SELECT 1 FROM machine_event d WHERE d.lot_id = l.lot_id AND d.event_type = 'wo_done'
                       AND (d.data->>'seq')::int = %(last)s AND d.ts <= o.shipped_ts)), '[]'::jsonb)
FROM customer_order o WHERE o.shipped_ts > %(lo)s AND o.shipped_ts <= %(hi)s
ORDER BY 1, 2, 3""", {"lo": lo, "hi": upto, "last": self.last_seq})

    def state_changes_since(self, machine_id: str, t0: datetime, t1: datetime) -> list[tuple[datetime, str]]:
        return [(r["ts"], r["state"]) for r in self._all(
            "SELECT ts, data->>'state' AS state FROM machine_event WHERE machine_id = %s AND event_type = 'state' "
            "AND ts > %s AND ts <= %s ORDER BY ts", (machine_id, t0, t1))]
