"""처리량 시험용: 설비를 N대로 복제해 최대 배속으로 발행하고 결과를 JSON으로 출력한다.

교대 없이 24시간 가동시킨다(가장 무거운 경우). 설비 ID는 BENCH-01.. 로 실제 데이터와 구분한다.
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
from dataclasses import replace

from . import config
from .config import Shift
from .core import Factory, WorkOrder
from .mqtt_io import MqttSink, connect
from .runner import RealtimeRunner


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machines", type=int, default=6)
    ap.add_argument("--speed", type=float, default=None, help="기본: 설정의 가장 빠른 배속")
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--prefix", default="BENCH")
    a = ap.parse_args()

    cfg = config.load()
    base = next(m for m in cfg.machines if m.process == "선반")  # 센서 3종을 내는 선반을 복제
    cfg = replace(
        cfg,
        shifts=[Shift("bench", 0, 24 * 60)],
        handover_min=0,
        machines=[replace(base, id=f"{a.prefix}-{i + 1:02d}") for i in range(a.machines)],
    )
    speed = a.speed or max(cfg.speed_options)
    client = connect(os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883")), "bench")
    sink = MqttSink(client, cfg)
    factory = Factory(cfg, sink)
    # 설비마다 아주 큰 작업지시 하나: 시험 내내 쉬지 않고 가공하게(셋업·공구 교체·짧은 정지는 그대로 생김)
    for m in cfg.machines:
        factory.submit(WorkOrder(f"WO-{m.id}", f"LOT-{m.id}", 1, m.process, m.id, "A", 1_000_000))
    runner = RealtimeRunner(factory, speed, [*cfg.speed_options, speed])

    stop = threading.Event()
    threading.Timer(a.seconds, stop.set).start()
    t0 = time.monotonic()
    runner.run(stop)
    elapsed = time.monotonic() - t0
    # 보내는 쪽 버퍼가 빌 때까지 기다린다
    while client._out_messages:  # noqa: SLF001
        time.sleep(0.05)
    client.loop_stop()
    client.disconnect()
    print(json.dumps({
        "machines": a.machines,
        "target_speed": speed,
        "achieved_speed": round(factory.now / elapsed, 2),
        "factory_minutes": factory.now,
        "real_seconds": round(elapsed, 2),
        "sensor_messages": sink.sensor_published,
        "sensor_messages_max": factory.now * a.machines * len(base.sensors),
        "published_total": sink.published,
        "msgs_per_sec": round(sink.published / elapsed, 1),
        "first_ts": cfg.factory_time(0).isoformat(),
        "last_ts": cfg.factory_time(factory.now).isoformat(),
    }))


if __name__ == "__main__":
    main()
