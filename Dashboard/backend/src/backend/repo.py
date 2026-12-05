"""DB 조회. API는 이 인터페이스만 알고, 테스트에서는 가짜로 바꾼다."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from psycopg_pool import ConnectionPool


class Repo(Protocol):
    def sensors(self, machine_id: str, metric: str, since: datetime | None, limit: int) -> list[tuple[datetime, float]]: ...
    def clock(self) -> tuple[datetime, float, datetime] | None: ...
    def ping(self) -> bool: ...


class PgRepo:
    def __init__(self, url: str) -> None:
        self.pool = ConnectionPool(url, min_size=1, max_size=5, open=True)

    def close(self) -> None:
        self.pool.close()

    def sensors(self, machine_id, metric, since, limit):
        # 최근 limit건을 가져와 시간 순으로 돌려준다
        sql = ("SELECT ts, value FROM sensor_reading WHERE machine_id = %s AND metric = %s"
               + (" AND ts > %s" if since else "") + " ORDER BY ts DESC LIMIT %s")
        args = (machine_id, metric, since, limit) if since else (machine_id, metric, limit)
        with self.pool.connection() as conn:
            rows = conn.execute(sql, args).fetchall()
        return list(reversed(rows))

    def clock(self):
        with self.pool.connection() as conn:
            return conn.execute("SELECT factory_ts, speed, updated_at FROM sim_clock WHERE id = 1").fetchone()

    def ping(self) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("SELECT 1").fetchone() == (1,)
