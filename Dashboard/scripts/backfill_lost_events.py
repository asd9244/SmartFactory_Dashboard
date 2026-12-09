"""잃은 설비 사건 되살리기(7일차, 결정 0032).

게이트웨이가 다시 켜지는 사이 OPC UA에서 사라진 사건을, 이어 돌리기 기록으로 공장을 다시 돌려 똑같이 만들어 넣는다.
같은 시드·같은 입력이면 같은 결과이고 사건 번호(실행 ID-순번)도 같다(재현성).

1) 기록(journal)대로 처음부터 다시 돌려 사건을 모은다(발행 없이, 센서는 버림)
2) 실시간 구간(설정 start_time부터 기록의 마지막 시각 1시간 전까지)에서 DB와 맞춰 본다
   - 같은 번호인데 내용(시각·설비·종류)이 다르거나, DB에만 있는 사건이 하나라도 있으면 다시 돌린 결과를 믿을 수 없으므로 멈춘다
3) --apply일 때만 DB에 없는 사건을 수집기와 같은 방식으로 넣는다(같은 번호는 건너뜀)

쓰는 법(Dashboard 폴더, 공장이 돌고 있어도 된다):
  docker compose cp simulator:/state <임시 폴더>
  uv run python scripts/backfill_lost_events.py <임시 폴더> postgresql://factory:factory@localhost:5432/factory [--apply]
기록 폴더는 복사본을 준다(읽을 때 저널 파일을 열어 두기 때문).
"""
from __future__ import annotations

import json
import sys
import time
from datetime import timedelta

import psycopg

from collector.parse import EventRow, parse
from simulator import config
from simulator.core import Factory
from simulator.journal import Journal, replay
from simulator.mqtt_io import MqttSink


class Collect:
    """MQTT 클라이언트 대신: 사건만 수집기와 같은 방식으로 읽어 모은다."""

    def __init__(self) -> None:
        self.events: list[EventRow] = []

    def publish(self, topic: str, body: str, qos: int = 0) -> None:
        if topic.endswith("/event"):
            self.events.append(parse(topic, body.encode()))


class EventsOnly(MqttSink):
    def sensor(self, r) -> None:   # 센서는 사건 번호와 무관하다. 수백만 건이라 모으지 않는다
        pass


def main(state_dir: str, db_url: str, apply: bool) -> None:
    cfg = config.load()
    journal = Journal(state_dir, "")
    r = journal.restored
    journal.close()
    out = Collect()
    sink = EventsOnly(out, cfg)
    sink.run_id = r.run_id
    t0 = time.monotonic()
    replay(Factory(cfg, sink), r)
    end = cfg.factory_time(r.resume_t) - timedelta(hours=1)   # 끝 쪽은 아직 DB에 쓰는 중일 수 있다
    start = cfg.start_time
    mine = {e.event_id: e for e in out.events if start <= e.ts < end}
    print(f"다시 돌림: {time.monotonic() - t0:.1f}초, 실행 {r.run_id}, 구간 {start} ~ {end}, 사건 {len(mine)}건")

    with psycopg.connect(db_url) as conn:
        rows = conn.execute("SELECT event_id, ts, machine_id, event_type FROM machine_event "
                            "WHERE ts >= %s AND ts < %s", (start, end)).fetchall()
        db = {eid: (ts, m, k) for eid, ts, m, k in rows}
        differ = [eid for eid, e in mine.items()
                  if eid in db and db[eid] != (e.ts, e.machine_id, e.event_type)]
        only_db = [eid for eid in db if eid not in mine]
        missing = sorted((e for eid, e in mine.items() if eid not in db), key=lambda e: e.ts)
        print(f"DB {len(db)}건: 같음 {len(db) - len(differ) - len(only_db)}, 내용 다름 {len(differ)}, "
              f"DB에만 있음 {len(only_db)}, DB에 없음 {len(missing)}")
        for eid in (differ + only_db)[:5]:
            print("  어긋남", eid, db.get(eid), mine.get(eid))
        if differ or only_db:
            sys.exit("다시 돌린 결과가 DB와 어긋납니다. 넣지 않고 멈춥니다.")
        gaps: dict[str, int] = {}
        for e in missing:
            k = e.ts.strftime("%Y-%m-%d %H시")
            gaps[k] = gaps.get(k, 0) + 1
        for k, n in gaps.items():
            print(f"  빠진 사건 {k}: {n}건")
        for e in missing[:10]:
            print("   ", e.ts.isoformat(timespec="seconds"), e.machine_id, e.event_type, e.event_id, e.lot_id or "")
        if not apply:
            print("확인만 했습니다. 넣으려면 --apply")
            return
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO machine_event (ts, machine_id, event_type, event_id, wo_id, lot_id, data) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
                [(e.ts, e.machine_id, e.event_type, e.event_id, e.wo_id, e.lot_id,
                  json.dumps(e.data, ensure_ascii=False)) for e in missing])
            print(f"넣음: {cur.rowcount if cur.rowcount >= 0 else len(missing)}건")
        conn.commit()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__)
    main(args[0], args[1], "--apply" in sys.argv)
