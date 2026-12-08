"""처리량 시험: 최대 배속에서 MQTT -> 수집기 -> DB가 밀리지 않는지 잰다.

준비: docker compose up -d 로 전체가 떠 있어야 한다.
실행(Dashboard 폴더에서): uv run python scripts/throughput_test.py [--machines 6 60] [--seconds 30] [--opcua]
--opcua: 6일차 경로(설비 -> OPC UA -> 엣지 게이트웨이 -> MQTT). 벤치를 edge-gateway 이미지에서 돌린다

벤치 모드 시뮬레이터(설비 ID BENCH-xx, 교대 없이 24시간 가동)를 별도 컨테이너로 돌리고,
보낸 센서 메시지 수와 DB에 저장된 수, 발행이 끝난 뒤 저장이 다 끝나기까지 걸린 시간을 잰다.
결과 기록: ../docs/eval/throughput.md
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time

import psycopg

DB = os.environ.get("BENCH_DATABASE_URL", "postgresql://factory:factory@localhost:5432/factory")
COMPOSE_ARGS = os.environ.get("BENCH_COMPOSE_ARGS", "").split()
COUNT_SQL = "SELECT count(*) FROM sensor_reading WHERE machine_id LIKE 'BENCH-%'"


def run_case(conn: psycopg.Connection, machines: int, seconds: float, opcua: bool = False) -> dict:
    conn.execute("DELETE FROM sensor_reading WHERE machine_id LIKE 'BENCH-%'")
    conn.execute("DELETE FROM machine_event WHERE machine_id LIKE 'BENCH-%'")
    out = subprocess.run(
        ["docker", "compose", *COMPOSE_ARGS, "run", "--rm", "--no-deps", "-T", "edge-gateway" if opcua else "simulator",
         "python", "-m", "simulator.bench", "--machines", str(machines), "--seconds", str(seconds),
         *(["--opcua"] if opcua else [])],
        check=True, capture_output=True, text=True,
    ).stdout
    bench = json.loads(out.strip().splitlines()[-1])
    expected = bench["sensor_messages"]
    t_end = time.monotonic()
    stored, last_change, prev = 0, t_end, -1
    while time.monotonic() - last_change < 5:
        stored = conn.execute(COUNT_SQL).fetchone()[0]
        if stored != prev:
            prev, last_change = stored, time.monotonic()
        if stored >= expected:
            break
        time.sleep(0.2)
    drain = time.monotonic() - t_end
    return {**bench, "stored": stored, "lost": expected - stored,
            "drain_after_publish_s": round(drain, 2),
            "pass": stored == expected and bench["achieved_speed"] >= 0.95 * bench["target_speed"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machines", type=int, nargs="+", default=[6, 60])
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--opcua", action="store_true")
    a = ap.parse_args()
    with psycopg.connect(DB, autocommit=True) as conn:
        for n in a.machines:
            r = run_case(conn, n, a.seconds, a.opcua)
            print(json.dumps(r, ensure_ascii=False))
        conn.execute("DELETE FROM sensor_reading WHERE machine_id LIKE 'BENCH-%'")
        conn.execute("DELETE FROM machine_event WHERE machine_id LIKE 'BENCH-%'")


if __name__ == "__main__":
    main()
