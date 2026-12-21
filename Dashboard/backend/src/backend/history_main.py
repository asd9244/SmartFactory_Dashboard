"""docker compose의 history 단계(한 번 돌고 끝남): 과거 데이터를 만들고 예지보전 모델을 학습한다.

1. DB가 비어 있으면 설정의 history.days일을 메모리에서 돌린다(history.simulate, MQTT 안 거침).
2. 센서·이벤트·정답·주문·LOT·작업지시·발주와 과거 기간 예지보전 점수를 한 트랜잭션으로 DB에 쓴다.
3. 시뮬레이터 이어 돌리기 기록(저널)을 써 둔다. 시뮬레이터가 켜지면 이 기록대로 빠르게 다시 돌려
   과거 데이터의 끝(설정의 start_time)부터 실시간으로 이어 간다(결정 0013의 방식 그대로).
4. 모델 파일(MODEL_DIR/pdm.pkl)을 저장한다. backend가 읽어 실시간으로 점수를 낸다.
이미 데이터가 있으면 DB는 건드리지 않는다. 모델 파일만 없으면 같은 시드로 메모리에서 다시 돌려 학습한다(같은 결과).
"""
from __future__ import annotations

import json
import logging
import os
import pickle
import time
import uuid
from pathlib import Path

import psycopg

from ml.features import HourlyBuilder
from ml.model import PdmModel, score_all
from simulator import config, errlog
from simulator.journal import config_fingerprint

from .history import history_config, simulate
from .pdm_store import SCORE_COLUMNS, score_row

log = logging.getLogger("history")
CHUNK = 100_000

COLUMNS = {
    "customer_order": "order_id, customer, product, qty, due_ts, created_ts, source, allocated, shipped_ts",
    "purchase_order": "po_id, material, qty, ordered_ts, due_ts, received_ts",
    "product_lot": "lot_id, order_id, product, qty, material_lot, created_ts, kind, material, issued_ts",
    "work_order": ("wo_id, lot_id, seq, process, machine_id, product, qty, planned_start, planned_end, created_ts, "
                   "dispatched_ts, received_ts"),
    "schedule_run": "run_id, ts, trigger, method, status, n_ops, tardy_min, setup_min, objective, items",
}


class DbSink:
    """시뮬레이터 결과를 묶음으로 COPY한다(한 연결, 한 트랜잭션). 이벤트 고유 번호는 실시간과 같은 규칙(실행 ID-순번)."""

    def __init__(self, conn: psycopg.Connection, cfg, run_id: str) -> None:
        self.conn, self.cfg, self.run_id = conn, cfg, run_id
        self.sensors, self.events, self.truths = [], [], []
        self.seq = 0
        self.counts = {"sensor": 0, "event": 0, "truth": 0}

    def sensor(self, r) -> None:
        self.sensors.append((self.cfg.factory_time(r.t), r.machine, r.metric, r.value))
        if len(self.sensors) >= CHUNK:
            self.flush()

    def event(self, e) -> None:
        self.seq += 1
        self.events.append((self.cfg.factory_time(e.t), e.machine, e.type, f"{self.run_id}-{self.seq}",
                            e.data.get("wo_id"), e.data.get("lot_id"), json.dumps(e.data, ensure_ascii=False)))
        if len(self.events) >= CHUNK:
            self.flush()

    def truth(self, t) -> None:
        self.truths.append((self.cfg.factory_time(t.t), t.kind, json.dumps(t.data, ensure_ascii=False)))

    def flush(self) -> None:
        with self.conn.cursor() as cur:
            for table, cols, rows in (
                ("sensor_reading", "ts, machine_id, metric, value", self.sensors),
                ("machine_event", "ts, machine_id, event_type, event_id, wo_id, lot_id, data", self.events),
                ("sim_truth", "ts, kind, data", self.truths),
            ):
                if rows:
                    with cur.copy(f"COPY {table} ({cols}) FROM STDIN") as cp:
                        for row in rows:
                            cp.write_row(row)
        self.counts["sensor"] += len(self.sensors)
        self.counts["event"] += len(self.events)
        self.counts["truth"] += len(self.truths)
        self.sensors, self.events, self.truths = [], [], []


def connect(url: str, retries: int = 60) -> psycopg.Connection:
    for i in range(retries):
        try:
            return psycopg.connect(url)
        except psycopg.OperationalError as e:
            log.warning("DB 연결 실패, 재시도 %d/%d: %s", i + 1, retries, str(e).strip()[:80])
            time.sleep(1)
    raise RuntimeError("DB에 연결할 수 없음")


def write_journal(state_dir: Path, run_id: str, cfg, log_items, end_t: float) -> None:
    """시뮬레이터 저널 형식(simulator/journal.py)으로 쓴다: 받은 명령(recv)과 넣은 시각(sub), 마지막 공장 시각."""
    from dataclasses import asdict

    from simulator.core import FaultCommand
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / "journal.jsonl.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for t, item in log_items:
            if isinstance(item, FaultCommand):
                f.write(json.dumps({"k": "recv", "fault": asdict(item)}, ensure_ascii=False) + "\n")
                key = item.cmd_id
            else:
                f.write(json.dumps({"k": "recv", "wo": asdict(item)}, ensure_ascii=False) + "\n")
                key = item.wo_id
            f.write(json.dumps({"k": "sub", "t": t, "id": key}) + "\n")
    os.replace(tmp, state_dir / "journal.jsonl")
    (state_dir / "clock.json").write_text(json.dumps({"t": end_t}), encoding="utf-8")
    (state_dir / "run.json").write_text(json.dumps({"run_id": run_id, "fingerprint": config_fingerprint(cfg.raw)}),
                                        encoding="utf-8")


def train(cfg, builder: HourlyBuilder) -> PdmModel:
    return PdmModel.train(builder.rows, builder.marks, {m.id: m.process for m in cfg.machines}, cfg.raw.get("pdm"))


def save_model(model: PdmModel, model_dir: Path, cfg) -> None:
    model_dir.mkdir(parents=True, exist_ok=True)
    tmp = model_dir / "pdm.pkl.tmp"
    with open(tmp, "wb") as f:
        pickle.dump(model, f)
    os.replace(tmp, model_dir / "pdm.pkl")
    meta = {"seed": cfg.seed, "days": cfg.history_days, "trained_until": cfg.live_start.isoformat(),
            "n_normal": model.n_normal, "n_train_rul": model.n_train_rul, "signature": model.signature,
            "mean_life_h": model.mean_life}
    (model_dir / "pdm.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = config.load()
    errlog.install("history", cfg)
    url = os.environ["DATABASE_URL"]
    state_dir = Path(os.environ.get("SIM_STATE_DIR", "/state"))
    model_dir = Path(os.environ.get("MODEL_DIR", "/models"))
    days = cfg.history_days
    if days <= 0:
        log.info("history.days = 0: 과거 데이터를 만들지 않는다")
        return
    conn = connect(url)
    has_data = conn.execute("SELECT EXISTS (SELECT 1 FROM machine_event)").fetchone()[0]
    journal_exists = (state_dir / "journal.jsonl").exists()
    if has_data or journal_exists:
        if has_data and not journal_exists:
            log.warning("DB에 데이터가 있는데 이어 돌리기 기록이 없습니다. 처음부터 하려면 docker compose down -v")
        if not (model_dir / "pdm.pkl").exists():
            log.info("모델 파일이 없어 같은 시드로 %g일을 메모리에서 다시 돌려 학습합니다(DB는 건드리지 않음)", days)
            b = HourlyBuilder.for_config(cfg)
            simulate(history_config(cfg), days, sinks=[b])
            b.flush()
            save_model(train(cfg, b), model_dir, cfg)
        log.info("과거 데이터가 이미 있습니다. 건너뜁니다")
        return

    t0 = time.monotonic()
    run_id = uuid.uuid4().hex[:8]
    sink = DbSink(conn, cfg, run_id)
    builder = HourlyBuilder.for_config(cfg)
    log.info("과거 데이터 생성 시작: %s ~ %s (%g일, 시드 %d)", cfg.start_time.date(), cfg.live_start.date(), days, cfg.seed)
    run = simulate(history_config(cfg), days, sinks=[sink, builder],
                   progress=lambda t: (t // 1440) % 30 == 0 and log.info("  %d일째", t // 1440))
    builder.flush()
    sink.flush()
    with conn.cursor() as cur:
        for table, rows in run.repo.table_rows().items():
            with cur.copy(f"COPY {table} ({COLUMNS[table]}) FROM STDIN") as cp:
                for row in rows:
                    cp.write_row(row)
        cur.execute("SELECT setval(pg_get_serial_sequence('schedule_run', 'run_id'), "
                    "coalesce((SELECT max(run_id) FROM schedule_run), 0) + 1, false)")
    log.info("시뮬레이션·DB 쓰기 %.0f초: 센서 %d, 이벤트 %d, 정답 %d", time.monotonic() - t0,
             sink.counts["sensor"], sink.counts["event"], sink.counts["truth"])
    model = train(cfg, builder)
    scores = score_all(model, builder.rows)
    with conn.cursor() as cur, cur.copy(f"COPY pdm_score ({SCORE_COLUMNS}) FROM STDIN") as cp:
        for sc in scores:
            cp.write_row(score_row(cfg, model, sc))
    conn.execute("INSERT INTO sim_clock (id, factory_ts, speed) VALUES (1, %s, %s) "
                 "ON CONFLICT (id) DO UPDATE SET factory_ts = excluded.factory_ts", (cfg.live_start, cfg.speed_default))
    # 저널을 먼저 임시 이름으로 쓰고 DB를 확정한 뒤 제자리에 둔다: DB 확정이 실패하면 저널도 남지 않는다
    tmp_dir = state_dir / ".history-tmp"   # 같은 볼륨 안이어야 제자리로 옮길 수 있다
    write_journal(tmp_dir, run_id, cfg, run.commander.log, run.end_t)
    conn.commit()
    state_dir.mkdir(parents=True, exist_ok=True)
    for name in ("journal.jsonl", "clock.json", "run.json"):
        os.replace(tmp_dir / name, state_dir / name)
    tmp_dir.rmdir()
    save_model(model, model_dir, cfg)
    log.info("완료 %.0f초: 1시간 줄 %d, 정상 구간 %s, 대표 센서 %s", time.monotonic() - t0, len(builder.rows),
             model.n_normal, model.signature)
    conn.close()


if __name__ == "__main__":
    main()
