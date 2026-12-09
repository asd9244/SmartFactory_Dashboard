"""MQTT를 구독해서 DB에 묶음으로 저장한다."""
from __future__ import annotations

import json
import logging
import os
import queue
import signal
import threading
import time

import paho.mqtt.client as mqtt
import psycopg

from .parse import ClockRow, EventRow, LogRow, SensorRow, TruthRow, parse

log = logging.getLogger("collector")

FLUSH_INTERVAL_S = float(os.environ.get("FLUSH_INTERVAL_S", "0.5"))
BATCH_SIZE = int(os.environ.get("BATCH_SIZE", "5000"))
READY_FILE = os.environ.get("READY_FILE", "/tmp/ready")


def connect_db(url: str, retries: int = 60) -> psycopg.Connection:
    for i in range(retries):
        try:
            return psycopg.connect(url, autocommit=False)
        except psycopg.OperationalError as e:
            log.warning("DB 연결 실패, 재시도 %d/%d: %s", i + 1, retries, str(e).strip()[:80])
            time.sleep(1)
    raise RuntimeError("DB에 연결할 수 없음")


ERROR_LOG_DDL = """
CREATE TABLE IF NOT EXISTS error_log (
    id         bigserial PRIMARY KEY,
    factory_ts timestamptz,
    real_ts    timestamptz NOT NULL,
    service    text NOT NULL,
    level      text NOT NULL,
    logger     text NOT NULL,
    message    text NOT NULL,
    detail     text,
    repeat     int NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS error_log_real_ts ON error_log (real_ts DESC);
"""


def ensure_schema(conn: psycopg.Connection) -> None:
    """7일차에 생긴 표: 이미 쓰던 DB(init.sql이 다시 돌지 않음)에도 만든다."""
    conn.execute(ERROR_LOG_DDL)
    conn.commit()


class Writer:
    def __init__(self, conn: psycopg.Connection, keep_days: float = 30) -> None:
        self.conn = conn
        self.inserted = 0
        self.factory_now = None        # 마지막으로 받은 공장 시각(오류 기록에 붙인다)
        self.keep_days = keep_days
        self._pruned = 0.0

    def write(self, rows: list) -> None:
        sensors = [r for r in rows if isinstance(r, SensorRow)]
        events = [r for r in rows if isinstance(r, EventRow)]
        clocks = [r for r in rows if isinstance(r, ClockRow)]
        truths = [r for r in rows if isinstance(r, TruthRow)]
        logs = [r for r in rows if isinstance(r, LogRow)]
        if clocks:
            self.factory_now = max(c.ts for c in clocks)
        with self.conn.cursor() as cur:
            if sensors:
                with cur.copy("COPY sensor_reading (ts, machine_id, metric, value) FROM STDIN") as cp:
                    for r in sensors:
                        cp.write_row((r.ts, r.machine_id, r.metric, r.value))
            if events:
                # 같은 이벤트가 두 번 오면(QoS1 재전송) event_id가 같으므로 두 번째는 버린다
                cur.executemany(
                    "INSERT INTO machine_event (ts, machine_id, event_type, event_id, wo_id, lot_id, data) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
                    [(r.ts, r.machine_id, r.event_type, r.event_id, r.wo_id, r.lot_id,
                      json.dumps(r.data, ensure_ascii=False)) for r in events],
                )
            if truths:
                cur.executemany(
                    "INSERT INTO sim_truth (ts, kind, data) VALUES (%s, %s, %s)",
                    [(r.ts, r.kind, json.dumps(r.data, ensure_ascii=False)) for r in truths],
                )
            if logs:
                cur.executemany(
                    "INSERT INTO error_log (factory_ts, real_ts, service, level, logger, message, detail, repeat) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    [(self.factory_now, r.real_ts, r.service, r.level, r.logger, r.message, r.detail, r.repeat)
                     for r in logs])
            if time.monotonic() - self._pruned > 600:   # 오래된 오류 기록은 10분마다 지운다(현실 시각 기준)
                cur.execute("DELETE FROM error_log WHERE real_ts < now() - %s * interval '1 day'", (self.keep_days,))
                self._pruned = time.monotonic()
            if clocks:
                last = max(clocks, key=lambda c: c.ts)
                cur.execute(
                    "INSERT INTO sim_clock (id, factory_ts, speed, updated_at) VALUES (1, %s, %s, now()) "
                    "ON CONFLICT (id) DO UPDATE SET factory_ts = EXCLUDED.factory_ts, "
                    "speed = EXCLUDED.speed, updated_at = now()",
                    (last.ts, last.speed),
                )
        self.conn.commit()
        self.inserted += len(sensors) + len(events) + len(truths)


def main() -> None:
    from simulator import config, errlog
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = config.load()
    errlog.install("collector", cfg)
    q: queue.Queue = queue.Queue()
    stats = {"received": 0, "bad": 0}

    def on_message(_c, _u, msg):
        stats["received"] += 1
        try:
            row = parse(msg.topic, msg.payload)
        except (ValueError, KeyError, TypeError) as e:
            stats["bad"] += 1
            log.warning("해석 못 한 메시지 %s: %s", msg.topic, e)
            return
        if row is not None:
            q.put(row)

    def on_connect(client, _u, _f, rc, _p):
        log.info("MQTT 연결됨 (%s)", rc)
        client.subscribe("factory/#", qos=1)

    def on_subscribe(_c, _u, _mid, _rc, _p):
        # docker healthcheck용 표시: 구독이 끝나야 시뮬레이터가 발행을 시작한다
        open(READY_FILE, "w").close()
        log.info("구독 완료: factory/#")

    writer = Writer(connect_db(os.environ["DATABASE_URL"]), float(errlog.settings(cfg.raw)["keep_days"]))
    ensure_schema(writer.conn)
    # 시작할 때 난 경고는 공장 시각을 받기 전이다: 마지막으로 저장한 공장 시각을 붙인다
    row = writer.conn.execute("SELECT factory_ts FROM sim_clock WHERE id = 1").fetchone()
    writer.conn.commit()
    writer.factory_now = row[0] if row else None
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="collector",
                         clean_session=False)  # 끊겼다 다시 붙어도 QoS1 메시지는 받는다
    client.on_message = on_message
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    host, port = os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883"))
    while True:
        try:
            client.connect(host, port, keepalive=30)
            break
        except OSError as e:
            log.warning("MQTT 연결 실패: %s", e)
            time.sleep(1)
    client.loop_start()

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    last_log = time.monotonic()
    while not stop.is_set():
        deadline = time.monotonic() + FLUSH_INTERVAL_S
        batch: list = []
        while len(batch) < BATCH_SIZE:
            try:
                batch.append(q.get(timeout=max(0.0, deadline - time.monotonic())))
            except queue.Empty:
                break
        if batch:
            writer.write(batch)
        if time.monotonic() - last_log > 10:
            log.info("받음 %d, 저장 %d, 대기열 %d, 오류 %d",
                     stats["received"], writer.inserted, q.qsize(), stats["bad"])
            last_log = time.monotonic()
    client.loop_stop()


if __name__ == "__main__":
    main()
