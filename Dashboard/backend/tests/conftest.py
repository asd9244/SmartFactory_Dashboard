"""DB 테스트 공용 도구. TEST_DATABASE_URL(관리용 DB 주소)이 있을 때만 쓴다.
그 서버에 시험용 DB를 새로 만들고 끝나면 지운다. 공장 DB는 건드리지 않는다."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

ADMIN_URL = os.environ.get("TEST_DATABASE_URL")
INIT_SQL = Path(__file__).resolve().parents[2] / "db" / "init.sql"


@contextmanager
def fresh_db(name: str):
    """빈 공장 DB(init.sql 적용)를 만들고 주소를 준다. 끝나면 지운다."""
    import psycopg
    from psycopg.conninfo import make_conninfo
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {name}")
    url = make_conninfo(ADMIN_URL, dbname=name)
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(INIT_SQL.read_text(encoding="utf-8"))
    try:
        yield url
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
