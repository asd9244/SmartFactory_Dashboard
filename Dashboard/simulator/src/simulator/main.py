"""실시간 모드: 시뮬레이터 핵심 + MQTT 발행."""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time

from . import config
from .core import Factory
from .journal import Journal, config_fingerprint, replay
from .mqtt_io import MqttSink, make_client, parse_workorder, start, speed_cmd_topic, workorder_cmd_topic
from .runner import RealtimeRunner

log = logging.getLogger("simulator")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = config.load()
    state_dir = os.environ.get("SIM_STATE_DIR")
    # 저널이 있으면 시뮬레이터가 꺼져 있던 동안의 작업지시를 브로커가 모아 두도록 고정 세션으로 붙는다.
    # 붙는 것(start)은 수신 함수를 단 뒤에 한다
    client = make_client("simulator", clean_session=not state_dir)
    sink = MqttSink(client, cfg)
    factory = Factory(cfg, sink)
    speed = float(os.environ.get("SIM_SPEED") or cfg.speed_default)

    journal = None
    if state_dir:
        fp = config_fingerprint(cfg.raw)
        journal = Journal(state_dir, fp)
        r = journal.restored
        sink.run_id = r.run_id
        if not r.is_new:
            if r.fingerprint != fp:
                log.warning("설정 파일이 처음 켰을 때와 다릅니다. 이어 돌린 결과가 전과 어긋날 수 있습니다. "
                            "처음부터 다시 하려면 docker compose down -v")
            sink.mute_before = r.resume_t
            t0 = time.monotonic()
            n = replay(factory, r)
            log.info("이어 돌리기: 작업지시 %d건을 다시 넣어 %s까지 복원 (%.1f초)",
                     n, cfg.factory_time(factory.now).isoformat(), time.monotonic() - t0)
            if r.speed is not None and r.speed in cfg.speed_options:
                speed = r.speed

    clock_every = cfg.clock_interval_min

    def on_tick(t: float, s: float) -> None:
        if int(t) % clock_every == 0:
            sink.clock(t, s)
        if journal:
            journal.clock(t)  # 이 시각 앞까지는 발행을 마쳤다

    runner = RealtimeRunner(factory, speed, cfg.speed_options, on_tick=on_tick,
                            on_submit=journal.submitted if journal else None)
    if journal:
        for wo in journal.restored.pending:  # 받았지만 넣기 전에 꺼진 작업지시
            runner.submit(wo)

    def on_cmd(_c, _u, msg):
        try:
            new = runner.set_speed(float(json.loads(msg.payload)["speed"]))
            log.info("배속 변경: %s", new)
            if journal:
                journal.speed(new)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 배속 명령 %r: %s", msg.payload, e)

    def on_workorder(_c, _u, msg):
        try:
            wo = parse_workorder(msg.payload)
            if journal:
                journal.received(wo)  # 수신 확인(PUBACK)은 이 함수가 끝난 뒤 나간다
            runner.submit(wo)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 작업지시 %r: %s", msg.payload[:200], e)

    client.message_callback_add(speed_cmd_topic(cfg), on_cmd)
    client.message_callback_add(workorder_cmd_topic(cfg), on_workorder)
    subs = [(speed_cmd_topic(cfg), 1), (workorder_cmd_topic(cfg), 1)]
    client.on_connect = lambda c, *_: c.subscribe(subs)  # 브로커가 재시작돼 다시 붙어도 구독을 되살린다
    start(client, os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883")))

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("시작: 설비 %d대, 배속 %s, 시드 %s", len(cfg.machines), runner.speed, cfg.seed)
    runner.run(stop)
    if journal:
        journal.close()
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
