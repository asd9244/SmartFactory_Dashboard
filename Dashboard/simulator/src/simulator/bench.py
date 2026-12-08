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
from .opcua_io import OpcUaSink
from .runner import RealtimeRunner


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machines", type=int, default=6)
    ap.add_argument("--speed", type=float, default=None, help="기본: 설정의 가장 빠른 배속")
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--prefix", default="BENCH")
    ap.add_argument("--opcua", action="store_true",
                    help="6일차 경로: OPC UA 서버 -> 엣지 게이트웨이(같은 컨테이너) -> MQTT. edge-gateway 이미지에서 돌린다")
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
    gw = None
    if a.opcua:
        gw = _start_gateway(cfg)
        sink = OpcUaSink(client, cfg, gw["server"])
    else:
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
    gw_out = {}
    if gw:
        gw_out = _stop_gateway(gw, sink.ua_sent)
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
        "path": "opcua" if a.opcua else "mqtt",
        **gw_out,
    }))


def _start_gateway(cfg) -> dict:
    """벤치용: OPC UA 서버와 게이트웨이(다른 스레드, 자기 MQTT 연결)를 띄우고 구독을 기다린다."""
    import asyncio

    from gateway.main import Bridge, run

    from .opcua_io import OpcUaServer
    server = OpcUaServer(cfg, "opc.tcp://127.0.0.1:4841/bench/")
    server.start()
    mq = connect(os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883")), "bench-gw")
    bridge = Bridge(cfg, lambda t, b, q: mq.publish(t, b, qos=q))
    holder: dict = {"server": server, "mq": mq, "bridge": bridge}

    def go():
        async def main_():
            holder["loop"], holder["stop"] = asyncio.get_running_loop(), asyncio.Event()
            await run(cfg, "opc.tcp://127.0.0.1:4841/bench/", bridge.publish, holder["stop"], bridge=bridge)
        asyncio.run(main_())
    holder["thread"] = threading.Thread(target=go, daemon=True)
    holder["thread"].start()
    if not server.wait_for_subscriber(30, min_items=len(cfg.machines)):
        raise RuntimeError("게이트웨이가 구독하지 않음")
    return holder


def _stop_gateway(gw: dict, expected: int) -> dict:
    """공장이 멈춘 뒤: 서버 큐를 비우고, 게이트웨이가 다 넘길 때까지(최대 60초) 기다린다."""
    t0 = time.monotonic()
    gw["server"].flush(60)
    b = gw["bridge"]
    while time.monotonic() - t0 < 60 and b.sensors + b.events < expected:
        time.sleep(0.1)
    lag = time.monotonic() - t0
    gw["loop"].call_soon_threadsafe(gw["stop"].set)
    gw["thread"].join(10)
    n = b.sensors + b.events
    while gw["mq"]._out_messages:  # noqa: SLF001
        time.sleep(0.05)
    gw["mq"].loop_stop()
    gw["server"].stop()
    return {"gateway_forwarded": n, "gateway_drain_s": round(lag, 2)}



if __name__ == "__main__":
    main()
