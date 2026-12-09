"""OPC UA 입출력(6일차, 결정 0026). 시뮬레이터가 OPC UA 서버(설비의 표준 계기판)가 된다.

주소 공간
- Objects/Factory/<설비 ID>: 설비 하나가 객체 하나
  - 센서마다 변수(Double). 값을 쓸 때 원천 시각(SourceTimestamp) = 공장 시각
  - 설비 사건은 MachineEventType 이벤트로 낸다(SourceName = 설비 ID, Payload = MQTT로 보내던 것과 같은 JSON).
    값 변수 하나로 내면 같은 순간의 사건이 덮여 빠질 수 있어서다(docs/eval/6일차-트윈-OPC-UA-근거.md)
공장 시각, 정답 표, 명령은 OPC UA를 거치지 않고 MQTT로 직접 다닌다.

게이트웨이 확인(7일차, 결정 0032)
- OPC UA 서버는 구독자가 없을 때 사건을 모아 두지 않는다. 게이트웨이가 다시 켜지는 몇 초 사이 사건 하나만 잃어도
  LOT이 끝나지 않은 채 남고 주문이 출하되지 않는다. 그래서 게이트웨이가 Objects/GatewayBeat(살아 있음, 1씩 증가)와
  Objects/GatewayAck(MQTT 브로커가 받았다고 확인한 마지막 사건 순번)를 ack_every_s마다 쓴다.
- GatewayBeat가 ack_timeout_s 동안 안 바뀌면 alive = False: 쓰기를 멈추고(큐에 그대로 둔다), 공장 시간도 멈춘다(main).
- 다시 붙으면 써 놓고 확인받지 못한 사건을 먼저 다시 쓴다. 같은 사건 번호라 수집기가 한 번만 저장한다.
  게이트웨이가 ack_timeout_s보다 빨리 다시 켜져도 마찬가지다: 게이트웨이는 연결마다 GatewayBeat를 임의의 큰 수부터
  1씩 세므로, 앞 값 + 1이 아니면 바뀐 것으로 보고 다시 쓴다(그사이 쓴 사건은 아무도 받지 못했다).
  잘못 바뀌었다고 봐도 겹친 사건은 번호가 같아 한 번만 저장되므로 해가 없다.
- 이어 돌리기 시각은 확인받지 못한 가장 이른 사건 앞까지만 적는다(safe_clock). 꺼졌다 켜져도 그 뒤를 다시 낸다.

asyncua는 비동기 라이브러리라 서버를 자기 스레드의 이벤트 루프에서 돌린다. 공장 스레드는 sensor()/event()로
큐에 넣기만 하고, 루프가 넣은 순서대로 하나씩 쓴다(순서 유지).
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from collections import deque
from datetime import datetime, timezone

from asyncua import Server, ua

from .config import FactoryConfig
from .core import MachineEvent, SensorReading
from .mqtt_io import MqttSink

log = logging.getLogger(__name__)
FOLDER = "Factory"
EVENT_TYPE = "MachineEventType"
BEAT_VAR = "GatewayBeat"
ACK_VAR = "GatewayAck"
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
        self.ack_timeout = float(s.get("ack_timeout_s", 2.0))
        self.alive = False          # 게이트웨이가 살아 있다고 확인됨(공장 스레드가 읽는다)
        self._ever_alive = False
        self._last_beat: tuple[int, float] | None = None   # (값, 바뀐 현실 시각)
        self._resend = False
        self._resend_list: list = []
        self.resent = 0             # 다시 쓴 사건 수
        self._lock = threading.Lock()
        self._unacked: deque = deque()   # [순번, 공장 분, 설비, 내용, 썼는지] 순번 순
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

    def event(self, machine: str, payload: dict, t: float | None = None) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        entry = None
        eid = str(payload.get("event_id", ""))
        if "-" in eid and t is not None:
            entry = [int(eid.rsplit("-", 1)[1]), float(t), machine, text, False]
            with self._lock:
                self._unacked.append(entry)
        self._loop.call_soon_threadsafe(self._q.put_nowait, ("e", machine, text, entry))

    def safe_clock(self, t: float) -> float:
        """이어 돌리기 시각: 게이트웨이가 확인하지 않은 가장 이른 사건의 1분 앞까지만(그 뒤는 다시 켜면 다시 낸다)."""
        with self._lock:
            first = self._unacked[0][1] if self._unacked else t
        return float(math.floor(min(t, first)))

    def unacked(self) -> int:
        with self._lock:
            return len(self._unacked)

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
            self._beat_node = await srv.nodes.objects.add_variable(idx, BEAT_VAR, ua.Variant(0, ua.VariantType.Int64))
            self._ack_node = await srv.nodes.objects.add_variable(idx, ACK_VAR, ua.Variant(0, ua.VariantType.Int64))
            await self._beat_node.set_writable()
            await self._ack_node.set_writable()
            self._loop, self._q = asyncio.get_running_loop(), asyncio.Queue()
        except BaseException as e:   # noqa: BLE001 - 시작한 쪽에 알린다
            self._error = e
            self._ready.set()
            return
        async with srv:
            self._ready.set()
            watch = asyncio.create_task(self._watch())
            while True:
                item = await self._q.get()
                try:
                    if item is None:
                        break
                    while not self.alive:   # 게이트웨이가 없으면 쓰지 않고 들고 기다린다(잃지 않게)
                        await asyncio.sleep(0.05)
                    if self._resend:
                        await self._resend_unacked()
                    await self._write(item)
                except Exception:   # noqa: BLE001 - 한 건이 실패해도 서버는 계속
                    log.exception("OPC UA 쓰기 실패: %r", item[:3])
                finally:
                    self._q.task_done()
            watch.cancel()
        self._done.set()

    async def _watch(self) -> None:
        """게이트웨이가 쓰는 살아 있음·확인 순번을 읽는다."""
        while True:
            try:
                beat = int(await self._beat_node.read_value())
                ack = int(await self._ack_node.read_value())
            except Exception:   # noqa: BLE001 - 읽기 한 번 실패는 다음에 다시
                await asyncio.sleep(0.1)
                continue
            now = time.monotonic()
            changed = self._last_beat is None or beat != self._last_beat[0]
            swapped = changed and self._last_beat is not None and beat != self._last_beat[0] + 1   # 새 게이트웨이
            alive = beat > 0 and (changed or now - self._last_beat[1] < self.ack_timeout)
            if self._ever_alive and alive and (swapped or not self.alive):
                self._schedule_resend("다시 붙음: 공장 시간을 다시 흐르게 합니다" if not self.alive
                                      else "바뀜(빨리 다시 켜짐)")
            if changed:   # 확인 순번은 다시 쓸 목록을 잡은 뒤에 반영한다(새 게이트웨이의 확인이 잃은 것을 덮지 않게)
                self._last_beat = (beat, now)
                with self._lock:
                    while self._unacked and self._unacked[0][4] and self._unacked[0][0] <= ack:
                        self._unacked.popleft()
            if alive:
                self._ever_alive = True
            elif self.alive:
                log.warning("엣지 게이트웨이 응답이 %g초 없음: 다시 붙을 때까지 공장 시간을 멈춥니다(사건을 잃지 않게)",
                            self.ack_timeout)
            self.alive = alive
            await asyncio.sleep(0.1)

    def _schedule_resend(self, why: str) -> None:
        with self._lock:
            self._resend_list = [e for e in self._unacked if e[4]]
        self._resend = True
        self._q.put_nowait(("r",))   # 큐가 비어 있어도 쓰는 쪽이 깨어나 다시 쓰게(새 것보다 먼저)
        log.info("엣지 게이트웨이 %s(확인 못 받은 사건 %d건 다시 보냄)", why, len(self._resend_list))

    async def _resend_unacked(self) -> None:
        self._resend = False
        again, self._resend_list = self._resend_list, []
        for e in again:
            await self._trigger(e[2], e[3])
            self.resent += 1

    async def _write(self, item) -> None:
        if item[0] == "r":   # 다시 쓰기 신호: 위에서 이미 다시 썼다
            return
        if item[0] == "s":
            _, m, metric, value, ts = item
            var = self._vars.get((m, metric))
            if var is None:
                log.warning("주소 공간에 없는 센서 %s/%s: 건너뜀", m, metric)
                return
            await var.write_value(ua.DataValue(ua.Variant(float(value), ua.VariantType.Double),
                                               SourceTimestamp=ts, ServerTimestamp=datetime.now(timezone.utc)))
        else:
            _, m, payload, entry = item
            await self._trigger(m, payload)
            if entry is not None:
                entry[4] = True
        self.written += 1

    async def _trigger(self, m: str, payload: str) -> None:
        gen = self._gens[m]
        gen.event.Payload = payload
        gen.event.Message = ua.LocalizedText(json.loads(payload).get("type", ""))
        await gen.trigger()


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
        self.ua.event(e.machine, self.event_payload(e), e.t)
