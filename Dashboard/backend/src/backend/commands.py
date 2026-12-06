"""시뮬레이터로 명령 보내기(MQTT). API는 이 인터페이스만 알고, 테스트에서는 가짜로 바꾼다."""
from __future__ import annotations

import json
import logging
from typing import Protocol

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)


class Commander(Protocol):
    def set_speed(self, speed: float) -> None: ...
    def set_paused(self, paused: bool) -> None: ...
    def send_work_order(self, machine_id: str, payload: dict) -> None: ...
    def send_fault(self, payload: dict) -> None: ...


class MqttCommander:
    def __init__(self, host: str, port: int, speed_topic: str, workorder_topic, fault_topic: str = "") -> None:
        self.speed_topic = speed_topic
        self.fault_topic = fault_topic
        self.workorder_topic = workorder_topic   # 설비 ID -> 토픽
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="backend")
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

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()
