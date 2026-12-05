"""DB 읽기·쓰기. API와 MES는 이 인터페이스만 알고, 테스트에서는 가짜로 바꾼다."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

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

    # ---- MES 쓰기 ----
    def order_exists(self, order_id: str) -> bool:
        return self._one("SELECT 1 AS x FROM customer_order WHERE order_id = %s", (order_id,)) is not None

    def machine_loads(self) -> dict[str, tuple[datetime, str]]:
        """설비마다 계획상 마지막 작업지시가 끝나는 시각과 그 제품. 다음 배정의 출발점."""
        rows = self._all("SELECT DISTINCT ON (machine_id) machine_id, planned_end, product FROM work_order "
                         "ORDER BY machine_id, planned_end DESC")
        return {r["machine_id"]: (r["planned_end"], r["product"]) for r in rows}

    def insert_plan(self, orders: list[Order], lots: list[LotPlan], wos: list[WorkOrderPlan]) -> None:
        """주문·LOT·작업지시를 한 번에(트랜잭션) 저장한다. 중간에 실패하면 아무것도 남지 않는다."""
        with self.pool.connection() as conn, conn.transaction():
            conn.cursor().executemany(
                "INSERT INTO customer_order (order_id, customer, product, qty, due_ts, created_ts) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [(o.order_id, o.customer, o.product, o.qty, o.due_ts, o.created_ts) for o in orders])
            conn.cursor().executemany(
                "INSERT INTO product_lot (lot_id, order_id, product, qty, material_lot, created_ts) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [(lt.lot_id, lt.order_id, lt.product, lt.qty, lt.material_lot, lt.created_ts) for lt in lots])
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

    def mark_dispatched(self, wo_id: str, ts: datetime) -> None:
        with self.pool.connection() as conn:
            conn.execute("UPDATE work_order SET dispatched_ts = %s WHERE wo_id = %s", (ts, wo_id))

    # ---- MES 읽기 ----
    def work_orders(self, limit: int, machine_id: str | None = None, lot_id: str | None = None) -> list[dict]:
        where, args = [], []
        if machine_id:
            where.append("w.machine_id = %s"); args.append(machine_id)
        if lot_id:
            where.append("w.lot_id = %s"); args.append(lot_id)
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
            "SELECT DISTINCT ON (machine_id) machine_id, ts, data->>'state' AS state, data->>'wo_id' AS wo_id "
            "FROM machine_event WHERE event_type = 'state' ORDER BY machine_id, ts DESC")

    def open_work_orders(self) -> dict[str, int]:
        """설비마다 아직 끝나지 않은 작업지시 수."""
        rows = self._all(
            "SELECT w.machine_id, count(*) AS n FROM work_order w WHERE NOT EXISTS ("
            "SELECT 1 FROM machine_event e WHERE e.wo_id = w.wo_id AND e.event_type = 'wo_done') GROUP BY 1")
        return {r["machine_id"]: r["n"] for r in rows}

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
