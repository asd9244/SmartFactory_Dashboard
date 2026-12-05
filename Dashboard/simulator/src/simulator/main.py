"""실시간 모드: 시뮬레이터 핵심 + MQTT 발행."""
from __future__ import annotations

import json
import logging
import os
import signal
import threading

from . import config
from .core import Factory
from .mqtt_io import MqttSink, connect, parse_workorder, speed_cmd_topic, workorder_cmd_topic
from .runner import RealtimeRunner

log = logging.getLogger("simulator")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = config.load()
    client = connect(os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883")), "simulator")
    sink = MqttSink(client, cfg)
    factory = Factory(cfg, sink)
    speed = float(os.environ.get("SIM_SPEED") or cfg.speed_default)

    clock_every = cfg.clock_interval_min
    runner = RealtimeRunner(factory, speed, cfg.speed_options,
                            on_tick=lambda t, s: sink.clock(t, s) if int(t) % clock_every == 0 else None)

    def on_cmd(_c, _u, msg):
        try:
            new = runner.set_speed(float(json.loads(msg.payload)["speed"]))
            log.info("배속 변경: %s", new)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 배속 명령 %r: %s", msg.payload, e)

    def on_workorder(_c, _u, msg):
        try:
            runner.submit(parse_workorder(msg.payload))
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 작업지시 %r: %s", msg.payload[:200], e)

    client.message_callback_add(speed_cmd_topic(cfg), on_cmd)
    client.message_callback_add(workorder_cmd_topic(cfg), on_workorder)
    subs = [(speed_cmd_topic(cfg), 1), (workorder_cmd_topic(cfg), 1)]
    client.on_connect = lambda c, *_: c.subscribe(subs)  # 브로커가 재시작돼 다시 붙어도 구독을 되살린다
    client.subscribe(subs)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("시작: 설비 %d대, 배속 %s, 시드 %s", len(cfg.machines), runner.speed, cfg.seed)
    runner.run(stop)
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
