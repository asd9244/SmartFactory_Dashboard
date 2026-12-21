"""시뮬레이터로 명령 보내기(MQTT). API는 이 인터페이스만 알고, 테스트에서는 가짜로 바꾼다."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from typing import Protocol

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)


class Commander(Protocol):
    def set_speed(self, speed: float) -> None: ...
    def set_paused(self, paused: bool) -> None: ...
    def send_work_order(self, machine_id: str, payload: dict) -> None: ...
    def send_fault(self, payload: dict) -> None: ...


class MqttCommander:
    def __init__(self, host: str, port: int, speed_topic: str, workorder_topic, fault_topic: str = "",
                 snapshot_cmd_topic: str = "", snapshot_topic: str = "", ack_topic: str = "") -> None:
        self.speed_topic = speed_topic
        self.fault_topic = fault_topic
        self.workorder_topic = workorder_topic   # 설비 ID -> 토픽
        self.snapshot_cmd_topic, self.snapshot_topic = snapshot_cmd_topic, snapshot_topic
        self._waiting: dict[str, list] = {}      # 요청 ID -> [Event, 답]
        self._received: set[str] = set()         # 시뮬레이터가 받았다고 알려 온 작업지시 ID(결정 0033)
        self._rlock = threading.Lock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="backend")
        subs = []
        if snapshot_topic:
            self.client.message_callback_add(snapshot_topic, self._on_snapshot)
            subs.append(snapshot_topic)
        if ack_topic:
            self.client.message_callback_add(ack_topic, self._on_ack)
            subs.append(ack_topic)
        if subs:
            self.client.on_connect = lambda c, *_: [c.subscribe(t, qos=1) for t in subs]   # 다시 붙어도 구독을 되살린다
        self.client.connect_async(host, port, keepalive=30)  # 브로커가 늦게 떠도 알아서 다시 붙는다
        self.client.loop_start()

    def _publish(self, topic: str, payload: dict) -> None:
        if not self.client.is_connected():
            raise ConnectionError("MQTT 브로커에 연결되지 않음")
        info = self.client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=1)
        info.wait_for_publish(timeout=3)
        if not info.is_published():
            raise ConnectionError("MQTT 발행 확인을 받지 못함")

    def set_speed(self, speed: float) -> None:
        self._publish(self.speed_topic, {"speed": speed})

    def set_paused(self, paused: bool) -> None:
        """배속 토픽으로 {"paused": true|false}를 보낸다. 시뮬레이터가 공장 시간을 멈추거나 다시 흐르게 한다."""
        self._publish(self.speed_topic, {"paused": paused})

    def send_work_order(self, machine_id: str, payload: dict) -> None:
        """작업지시 하달: 설비의 명령 토픽으로 보낸다."""
        self._publish(self.workorder_topic(machine_id), payload)

    def send_fault(self, payload: dict) -> None:
        """제어 화면의 고장·조짐 명령."""
        self._publish(self.fault_topic, payload)

    def _on_ack(self, _c, _u, msg) -> None:
        try:
            wo_id = str(json.loads(msg.payload)["wo_id"])
        except (ValueError, KeyError, TypeError):
            log.warning("잘못된 작업지시 수신 확인 %r", msg.payload[:200])
            return
        with self._rlock:
            self._received.add(wo_id)

    def take_received(self) -> set[str]:
        """지난번 이후 시뮬레이터가 받았다고 알려 온 작업지시 ID. 이 함수가 있으면 MES가 확인을 기다린다(결정 0033)."""
        with self._rlock:
            got, self._received = self._received, set()
        return got

    def _on_snapshot(self, _c, _u, msg) -> None:
        try:
            body = json.loads(msg.payload)
        except ValueError:
            return
        w = self._waiting.get(str(body.get("req")))
        if w:
            w[1] = body
            w[0].set()

    def request_snapshot(self, timeout: float, retry_s: float = 5.0) -> dict:
        """디지털 트윈: 시뮬레이터에 지금 상태 요약을 요청하고 답을 기다린다. 못 받으면 TimeoutError.

        요청은 브로커가 모아 두지 않는다(시뮬레이터가 이어 돌리기로 복원하는 동안은 아직 구독 전이라 사라진다).
        그래서 답이 올 때까지 retry_s초마다 같은 요청을 다시 보낸다. 시뮬레이터는 같은 요청 ID에 한 번만 답한다."""
        req = uuid.uuid4().hex[:12]
        w = self._waiting[req] = [threading.Event(), None]
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    self._publish(self.snapshot_cmd_topic, {"req": req})
                except ConnectionError:
                    pass   # 브로커가 아직이면 다음 차례에 다시
                left = deadline - time.monotonic()
                if w[0].wait(max(0.0, min(retry_s, left))):
                    return w[1]
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"시뮬레이터가 {timeout:g}초 안에 상태 요약을 보내지 않음")
        finally:
            self._waiting.pop(req, None)

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()
