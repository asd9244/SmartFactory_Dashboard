"""엣지 게이트웨이(결정 0026): OPC UA -> 게이트웨이를 거친 MQTT 발행이 시뮬레이터가 직접 보내던 것과 똑같은지."""
from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from collections import defaultdict

import pytest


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


def _gateway(port, capture):
    """게이트웨이 하나를 스레드로 띄운다. 끄는 함수를 돌려준다."""
    stop, holder = asyncio.Event(), {}

    def gw():
        async def go():
            holder["loop"] = asyncio.get_running_loop()
            await run(CFG, f"opc.tcp://127.0.0.1:{port}/factory/", capture.publish, stop)
        asyncio.run(go())
    th = threading.Thread(target=gw, daemon=True)
    th.start()

    def close():
        while "loop" not in holder:
            time.sleep(0.05)
        holder["loop"].call_soon_threadsafe(stop.set)
        th.join(10)
    return close


def _wait(cond, timeout):
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.1)
    return cond()


def _events(*captures):
    return {json.loads(b)["event_id"]: b for c in captures for t, v in c.by_topic.items()
            if t.endswith("/event") for b, _ in v}


@pytest.mark.parametrize("quick", [False, True])
def test_gateway_restart_loses_no_events(quick):
    """게이트웨이를 껐다 켜도 사건은 하나도 잃지 않는다(결정 0032). 끈 직후에 낸 사건은 아무도 못 받지만,
    확인을 못 받았으므로 새 게이트웨이가 붙으면 다시 쓴다. 겹친 것은 사건 번호가 같아 하나로 센다.
    quick: 살아 있음이 끊겼다고 보기(2초) 전에 새 게이트웨이가 붙는 경우(실제로 1.3초 만에 다시 켜져 잃었다)."""
    direct = Capture()
    dsink = MqttSink(direct, CFG)
    dsink.run_id = "run1"
    for _ in _drive(dsink, 1440):
        pass
    want = _events(direct)

    port = random.randint(48500, 48999)
    server = OpcUaServer(CFG, f"opc.tcp://127.0.0.1:{port}/factory/")
    server.start()
    first, second = Capture(), Capture()
    close_first = _gateway(port, first)
    close_second = None
    try:
        assert _wait(lambda: server.alive, 20)
        usink = OpcUaSink(Capture(), CFG, server)
        usink.run_id = "run1"
        steps = _drive(usink, 1440)
        for t in steps:            # 앞 절반은 게이트웨이가 있을 때
            server.flush()
            if t >= 720:
                break
        close_first()              # 게이트웨이 꺼짐: 바로 뒤 사건은 받을 곳이 없다
        for _ in steps:            # 나머지 절반(살아 있음이 끊기면 서버가 들고 기다린다)
            pass
        if not quick:
            assert _wait(lambda: not server.alive, 5)
        close_second = _gateway(port, second)
        assert _wait(lambda: server.alive, 20)
        server.flush()
        assert _wait(lambda: server.unacked() == 0, 20)
    finally:
        if close_second:
            close_second()
        server.stop()
    got = _events(first, second)
    assert got.keys() == want.keys()
    assert all(got[k] == want[k] for k in want)
    assert server.resent > 0       # 끈 직후 사건을 실제로 다시 썼다
