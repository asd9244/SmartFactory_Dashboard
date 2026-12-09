"""엣지 게이트웨이(6일차, 결정 0026). 설비의 OPC UA 서버에서 센서값과 설비 사건을 읽어 MQTT로 낸다.

토픽과 내용은 시뮬레이터가 MQTT로 직접 보내던 것과 같다. 그래서 수집기부터 뒤쪽은 바뀌지 않는다.
- 센서: 변수 구독. 값이 같아도 원천 시각이 바뀌면 알리게 한다(설비가 쉴 때 같은 값이 이어질 수 있다).
  구독을 만들면 서버가 지금 값을 한 번 보내 주는데, 그건 이미 낸 값(또는 처음 값)이라 내지 않는다
- 사건: 이벤트 구독. Payload가 MQTT로 보낼 JSON 그대로다
연결이 끊기면 다시 붙는다. 끊긴 동안의 센서값은 잃는다(OPC UA 서버는 구독자가 없을 때 값을 모아 두지 않는다).
사건은 잃지 않는다(7일차, 결정 0032): ack_every_s마다 서버의 GatewayBeat(살아 있음)와 GatewayAck(브로커가 받았다고
확인한 마지막 사건 순번)를 쓴다. 시뮬레이터는 이게 끊기면 공장 시간을 멈추고, 다시 붙으면 확인 못 받은 사건을 다시 쓴다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import signal
from collections import deque
from datetime import timezone
from pathlib import Path
from typing import Callable

from asyncua import Client, ua

from simulator import config, errlog
from simulator.config import FactoryConfig
from simulator.mqtt_io import QOS_EVENT, QOS_SENSOR, connect, machine_topic
from simulator.opcua_io import ACK_VAR, BEAT_VAR, EVENT_TYPE, FOLDER, settings

log = logging.getLogger("gateway")
Publish = Callable[[str, str, int], None]
READY = Path("/tmp/ready")


class Bridge:
    """OPC UA 알림 -> MQTT 발행 내용. 발행(publish)은 밖에서 받는다(테스트에서는 목록에 모은다)."""

    def __init__(self, cfg: FactoryConfig, publish: Publish) -> None:
        self.cfg, self.publish = cfg, publish
        self.tz = cfg.start_time.tzinfo
        self.where: dict = {}        # 노드 ID -> (설비, 센서)
        self.seen: set = set()       # 첫 알림(지금 값)을 받은 노드
        self.sensors = self.events = 0
        self.ack = 0                 # 브로커가 받았다고 확인한 마지막 사건 순번
        self._pending: deque = deque()   # (순번, 발행 결과) 발행한 순서대로

    def datachange_notification(self, node, val, data) -> None:
        nid = node.nodeid
        if nid not in self.seen:
            self.seen.add(nid)
            return
        m, metric = self.where[nid]
        ts = data.monitored_item.Value.SourceTimestamp
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        body = json.dumps({"ts": ts.astimezone(self.tz).isoformat(), "value": val}, ensure_ascii=False)
        self.publish(machine_topic(self.cfg, m, metric), body, QOS_SENSOR)
        self.sensors += 1

    def event_notification(self, ev) -> None:
        info = self.publish(machine_topic(self.cfg, ev.SourceName, "event"), ev.Payload, QOS_EVENT)
        self.events += 1
        try:
            seq = int(str(json.loads(ev.Payload)["event_id"]).rsplit("-", 1)[1])
        except (ValueError, KeyError, TypeError, IndexError):
            return
        self._pending.append((seq, info))

    def acked(self) -> int:
        """브로커가 받았다고 확인한(QoS1 PUBACK) 사건까지의 순번. 발행 결과가 없으면(시험) 바로 확인으로 본다."""
        while self._pending:
            seq, info = self._pending[0]
            if info is not None and not info.is_published():
                break
            self._pending.popleft()
            self.ack = max(self.ack, seq)
        return self.ack

    def status_change_notification(self, status) -> None:
        log.warning("OPC UA 구독 상태 변화: %s", status)


async def subscribe(client: Client, bridge: Bridge, cfg: FactoryConfig) -> int:
    """Factory 폴더 아래 설비마다 센서 변수와 사건 이벤트를 구독한다. 구독한 항목 수를 돌려준다."""
    s = settings(cfg)
    ns = await client.get_namespace_index(s.get("namespace", "urn:smartfactory:cnc"))
    folder = await client.nodes.objects.get_child(f"{ns}:{FOLDER}")
    etype = await client.nodes.base_event_type.get_child(f"{ns}:{EVENT_TYPE}")
    machines = await folder.get_children()
    period, queue = float(s.get("publish_ms", 100)), int(s.get("queue_size", 1000))
    sub = await client.create_subscription(period, bridge)
    nodes = []
    bridge.where, bridge.seen = {}, set()
    for obj in machines:
        m = (await obj.read_browse_name()).Name
        for var in await obj.get_variables():
            bridge.where[var.nodeid] = (m, (await var.read_browse_name()).Name)
            nodes.append(var)
    flt = ua.DataChangeFilter(Trigger=ua.DataChangeTrigger.StatusValueTimestamp)
    await sub._subscribe(nodes, ua.AttributeIds.Value, mfilter=flt, queuesize=queue, sampling_interval=0.0)  # noqa: SLF001
    for obj in machines:
        await sub.subscribe_events(obj, etype, queuesize=queue)
    log.info("구독: 설비 %d대, 센서 %d개, 사건 이벤트(발행 %gms, 큐 %d)", len(machines), len(nodes), period, queue)
    return len(nodes) + len(machines)


async def run(cfg: FactoryConfig, endpoint: str, publish: Publish, stop: asyncio.Event,
              on_ready: Callable[[], None] | None = None, retry_s: float = 1.0, bridge: Bridge | None = None) -> Bridge:
    """연결 -> 구독 -> 끊기면 다시. stop이 켜지면 끝낸다. bridge를 주면 그걸 쓴다(진행 수를 밖에서 보려고)."""
    bridge = bridge or Bridge(cfg, publish)
    while not stop.is_set():
        client = Client(endpoint, timeout=10)
        try:
            async with client:
                await subscribe(client, bridge, cfg)
                ns = await client.get_namespace_index(settings(cfg).get("namespace", "urn:smartfactory:cnc"))
                beat_node = await client.nodes.objects.get_child(f"{ns}:{BEAT_VAR}")
                ack_node = await client.nodes.objects.get_child(f"{ns}:{ACK_VAR}")
                every = float(settings(cfg).get("ack_every_s", 0.5))
                if on_ready:
                    on_ready()
                beat = random.randint(1, 2**40)   # 연결마다 임의의 수부터: 시뮬레이터가 게이트웨이가 바뀐 것을 안다
                while not stop.is_set():
                    await client.check_connection()
                    beat += 1   # 확인 순번을 먼저 쓴다: 시뮬레이터는 살아 있음이 바뀔 때 확인 순번을 읽는다
                    await ack_node.write_value(ua.Variant(bridge.acked(), ua.VariantType.Int64))
                    await beat_node.write_value(ua.Variant(beat, ua.VariantType.Int64))
                    try:
                        await asyncio.wait_for(stop.wait(), every)
                    except TimeoutError:
                        pass
        except (OSError, TimeoutError, ua.UaError, asyncio.CancelledError, ConnectionError) as e:
            if stop.is_set():
                break
            log.warning("OPC UA 연결 실패·끊김(%s): %s, %g초 뒤 다시", endpoint, type(e).__name__, retry_s)
            READY.unlink(missing_ok=True)
            try:
                await asyncio.wait_for(stop.wait(), retry_s)
            except TimeoutError:
                pass
    return bridge


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)
    # 연결이 끊기면 라이브러리가 Traceback을 남긴다. 끊김은 아래 run()이 경고 한 줄로 남기고 다시 붙으므로 끈다
    logging.getLogger("asyncua.client.ua_session").setLevel(logging.CRITICAL)
    cfg = config.load()
    errlog.install("edge-gateway", cfg)
    endpoint = os.environ.get("OPCUA_ENDPOINT", "opc.tcp://localhost:4840/factory/")
    mq = connect(os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883")), "edge-gateway")

    def publish(topic: str, body: str, qos: int):
        return mq.publish(topic, body, qos=qos)   # 발행 결과(브로커 확인 여부)를 사건 확인에 쓴다

    async def go() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:   # Windows
                pass
        b = await run(cfg, endpoint, publish, stop, on_ready=lambda: READY.write_text("ok"))
        log.info("끝: 센서 %d건, 사건 %d건 발행", b.sensors, b.events)

    asyncio.run(go())
    mq.loop_stop()
    mq.disconnect()


if __name__ == "__main__":
    main()
