"""엣지 게이트웨이(결정 0026): OPC UA -> 게이트웨이를 거친 MQTT 발행이 시뮬레이터가 직접 보내던 것과 똑같은지."""
from __future__ import annotations

import asyncio
import random
import threading
import time
from collections import defaultdict


from gateway.main import run
from simulator import config
from simulator.core import Factory, FaultCommand, WorkOrder
from simulator.mqtt_io import MqttSink, clock_topic, truth_topic
from simulator.opcua_io import OpcUaServer, OpcUaSink

CFG = config.load()
ROUTE = {"선반": "L-01", "밀링": "M-01", "연마": "G-01", "검사": "Q-01"}


def _wos():
    out = []
    for lot, prod, qty in (("L1", "A", 30), ("L2", "B", 40), ("L3", "C", 20)):
        out += [WorkOrder(f"{lot}-{i + 1}", lot, i + 1, p, ROUTE[p], prod, qty) for i, p in enumerate(CFG.processes)]
    return out


class Capture:
    """MQTT 클라이언트 대신: 발행한 (토픽, 내용)을 토픽별로 모은다."""

    def __init__(self):
        self.by_topic = defaultdict(list)
        self.lock = threading.Lock()

    def publish(self, topic, body, qos=0):
        with self.lock:
            self.by_topic[topic].append((body, qos))


def _drive(sink, minutes):
    f = Factory(CFG, sink)
    for wo in _wos():
        f.submit(wo)
    for t in range(60, minutes + 1, 60):
        f.run_until(t)
        if t == 600:
            f.inject(FaultCommand("c1", "L-01", "breakdown"))
        yield t


def test_gateway_output_equals_direct_mqtt():
    minutes = 2 * 1440
    direct = Capture()
    sink = MqttSink(direct, CFG)
    sink.run_id = "run1"
    for _ in _drive(sink, minutes):
        pass

    port = random.randint(48500, 48999)
    server = OpcUaServer(CFG, f"opc.tcp://127.0.0.1:{port}/factory/")
    server.start()
    via = Capture()
    stop = asyncio.Event()
    holder = {}

    def gw():
        async def go():
            holder["loop"] = asyncio.get_running_loop()
            holder["bridge"] = await run(CFG, f"opc.tcp://127.0.0.1:{port}/factory/", via.publish, stop)
        asyncio.run(go())
    th = threading.Thread(target=gw, daemon=True)
    th.start()
    try:
        assert server.wait_for_subscriber(20, min_items=len(CFG.machines))
        usink = OpcUaSink(via, CFG, server)    # 정답 표·공장 시각은 MQTT(via)로 바로
        usink.run_id = "run1"
        for _ in _drive(usink, minutes):
            server.flush()
        want = sum(len(v) for v in direct.by_topic.values())
        deadline = time.monotonic() + 30
        while sum(len(v) for v in via.by_topic.values()) < want and time.monotonic() < deadline:
            time.sleep(0.2)
    finally:
        holder["loop"].call_soon_threadsafe(stop.set)
        th.join(10)
        server.stop()
    assert set(via.by_topic) == set(direct.by_topic)
    for topic in direct.by_topic:
        assert via.by_topic[topic] == direct.by_topic[topic], topic
    assert truth_topic(CFG) in direct.by_topic and any(t.endswith("/event") for t in direct.by_topic)
    assert clock_topic(CFG) not in direct.by_topic   # 이 시험은 공장 시각을 내지 않는다


def test_repeated_same_value_is_still_delivered():
    """설비가 쉴 때 같은 값이 이어져도 빠지면 안 된다(원천 시각이 바뀌면 알림)."""
    from datetime import datetime, timedelta, timezone
    port = random.randint(48500, 48999)
    server = OpcUaServer(CFG, f"opc.tcp://127.0.0.1:{port}/factory/")
    server.start()
    via, stop, holder = Capture(), asyncio.Event(), {}

    def gw():
        async def go():
            holder["loop"] = asyncio.get_running_loop()
            await run(CFG, f"opc.tcp://127.0.0.1:{port}/factory/", via.publish, stop)
        asyncio.run(go())
    th = threading.Thread(target=gw, daemon=True)
    th.start()
    try:
        assert server.wait_for_subscriber(20)
        t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
        for i in range(5):
            server.sensor("L-01", "vibration_rms", 1.5, t0 + timedelta(minutes=i))
        server.flush()
        deadline = time.monotonic() + 10
        while sum(len(v) for v in via.by_topic.values()) < 5 and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        holder["loop"].call_soon_threadsafe(stop.set)
        th.join(10)
        server.stop()
    got = [b for v in via.by_topic.values() for b, _ in v]
    assert len(got) == 5
