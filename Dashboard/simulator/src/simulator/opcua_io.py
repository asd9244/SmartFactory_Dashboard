"""OPC UA 입출력(6일차, 결정 0026). 시뮬레이터가 OPC UA 서버(설비의 표준 계기판)가 된다.

주소 공간
- Objects/Factory/<설비 ID>: 설비 하나가 객체 하나
  - 센서마다 변수(Double). 값을 쓸 때 원천 시각(SourceTimestamp) = 공장 시각
  - 설비 사건은 MachineEventType 이벤트로 낸다(SourceName = 설비 ID, Payload = MQTT로 보내던 것과 같은 JSON).
    값 변수 하나로 내면 같은 순간의 사건이 덮여 빠질 수 있어서다(docs/eval/6일차-트윈-OPC-UA-근거.md)
공장 시각, 정답 표, 명령은 OPC UA를 거치지 않고 MQTT로 직접 다닌다.

asyncua는 비동기 라이브러리라 서버를 자기 스레드의 이벤트 루프에서 돌린다. 공장 스레드는 sensor()/event()로
큐에 넣기만 하고, 루프가 넣은 순서대로 하나씩 쓴다(순서 유지).
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timezone

from asyncua import Server, ua

from .config import FactoryConfig
from .core import MachineEvent, SensorReading
from .mqtt_io import MqttSink

log = logging.getLogger(__name__)
FOLDER = "Factory"
EVENT_TYPE = "MachineEventType"
ENABLED_ENV = "OPCUA_ENABLED"


def settings(cfg: FactoryConfig) -> dict:
    return cfg.raw.get("opcua") or {}


def metrics_of(cfg: FactoryConfig) -> dict[str, list[str]]:
    """설비별 센서 이름. 마지막 공정(검사)은 지름 측정값도 낸다."""
    last = cfg.processes[-1]
    return {m.id: list(m.sensors) + (["diameter"] if m.process == last else []) for m in cfg.machines}


class OpcUaServer:
    def __init__(self, cfg: FactoryConfig, endpoint: str | None = None) -> None:
        s = settings(cfg)
        self.cfg = cfg
        self.endpoint = endpoint or s.get("endpoint", "opc.tcp://0.0.0.0:4840/factory/")
        self.namespace = s.get("namespace", "urn:smartfactory:cnc")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._q: asyncio.Queue | None = None
        self._ready = threading.Event()
        self._done = threading.Event()
        self._error: BaseException | None = None
        self._thread: threading.Thread | None = None
        self.server: Server | None = None
        self.written = 0

    # ---- 공장 스레드에서 부른다 ----
    def start(self, timeout: float = 30) -> None:
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="opcua", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError(f"OPC UA 서버가 {timeout:g}초 안에 뜨지 않음: {self._error}")
        if self._error:
            raise RuntimeError(f"OPC UA 서버 시작 실패: {self._error}")
        log.info("OPC UA 서버: %s (설비 %d대)", self.endpoint, len(self.cfg.machines))

    def sensor(self, machine: str, metric: str, value: float, ts: datetime) -> None:
        self._loop.call_soon_threadsafe(self._q.put_nowait, ("s", machine, metric, value, ts))

    def event(self, machine: str, payload: dict) -> None:
        self._loop.call_soon_threadsafe(self._q.put_nowait, ("e", machine, json.dumps(payload, ensure_ascii=False)))

    def subscribed_items(self) -> int:
        """지금 구독 중인 항목 수(게이트웨이가 붙었는지 보는 데 쓴다)."""
        fut = asyncio.run_coroutine_threadsafe(self._count(), self._loop)
        return fut.result(timeout=5)

    def wait_for_subscriber(self, timeout: float, min_items: int = 1) -> bool:
        """게이트웨이가 구독할 때까지 기다린다. 그 전에 낸 값은 아무도 받지 않으므로."""
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.subscribed_items() >= min_items:
                return True
            time.sleep(0.2)
        return False

    def flush(self, timeout: float = 10) -> None:
        """큐에 넣은 것을 다 쓸 때까지 기다린다."""
        fut = asyncio.run_coroutine_threadsafe(self._q.join(), self._loop)
        fut.result(timeout=timeout)

    def stop(self) -> None:
        if self._loop and not self._done.is_set():
            self._loop.call_soon_threadsafe(self._q.put_nowait, None)
            self._done.wait(10)

    # ---- 서버 스레드 ----
    async def _count(self) -> int:
        subs = self.server.iserver.subscription_service.subscriptions
        return sum(len(s.monitored_item_srv._monitored_items) for s in subs.values())  # noqa: SLF001

    async def _main(self) -> None:
        try:
            srv = self.server = Server()
            await srv.init()
            srv.set_endpoint(self.endpoint)
            srv.set_server_name("SmartFactory CNC simulator")
            srv.set_security_policy([ua.SecurityPolicyType.NoSecurity])
            idx = await srv.register_namespace(self.namespace)
            folder = await srv.nodes.objects.add_folder(idx, FOLDER)
            etype = await srv.create_custom_event_type(idx, EVENT_TYPE, ua.ObjectIds.BaseEventType,
                                                       [("Payload", ua.VariantType.String)])
            self._vars, self._gens = {}, {}
            for m, metrics in metrics_of(self.cfg).items():
                obj = await folder.add_object(idx, m)
                for metric in metrics:
                    self._vars[(m, metric)] = await obj.add_variable(idx, metric, ua.Variant(0.0, ua.VariantType.Double))
                gen = await srv.get_event_generator(etype, obj)
                gen.event.SourceName = m
                self._gens[m] = gen
            self._loop, self._q = asyncio.get_running_loop(), asyncio.Queue()
        except BaseException as e:   # noqa: BLE001 - 시작한 쪽에 알린다
            self._error = e
            self._ready.set()
            return
        async with srv:
            self._ready.set()
            while True:
                item = await self._q.get()
                try:
                    if item is None:
                        break
                    await self._write(item)
                except Exception:   # noqa: BLE001 - 한 건이 실패해도 서버는 계속
                    log.exception("OPC UA 쓰기 실패: %r", item[:3])
                finally:
                    self._q.task_done()
        self._done.set()

    async def _write(self, item) -> None:
        if item[0] == "s":
            _, m, metric, value, ts = item
            var = self._vars.get((m, metric))
            if var is None:
                log.warning("주소 공간에 없는 센서 %s/%s: 건너뜀", m, metric)
                return
            await var.write_value(ua.DataValue(ua.Variant(float(value), ua.VariantType.Double),
                                               SourceTimestamp=ts, ServerTimestamp=datetime.now(timezone.utc)))
        else:
            _, m, payload = item
            gen = self._gens[m]
            gen.event.Payload = payload
            gen.event.Message = ua.LocalizedText(json.loads(payload).get("type", ""))
            await gen.trigger()
        self.written += 1


class OpcUaSink(MqttSink):
    """센서값과 설비 사건은 OPC UA 서버로, 정답 표와 공장 시각은 MQTT로(결정 0026).
    이벤트 고유 번호와 이어 돌리기 중 발행 막기(mute_before)는 MqttSink와 똑같이 센다."""

    def __init__(self, client, cfg: FactoryConfig, server: OpcUaServer) -> None:
        super().__init__(client, cfg)
        self.ua = server
        self.ua_sent = 0      # OPC UA로 낸 수(센서 + 사건)

    def sensor(self, r: SensorReading) -> None:
        if r.t < self.mute_before:
            return
        self.sensor_published += 1
        self.published += 1
        self.ua_sent += 1
        self.ua.sensor(r.machine, r.metric, r.value, self.cfg.factory_time(r.t).astimezone(timezone.utc))

    def event(self, e: MachineEvent) -> None:
        self._event_seq += 1
        if e.t < self.mute_before:
            return
        self.published += 1
        self.ua_sent += 1
        self.ua.event(e.machine, self.event_payload(e))
