"""시뮬레이터로 명령 보내기(MQTT). API는 이 인터페이스만 알고, 테스트에서는 가짜로 바꾼다."""
from __future__ import annotations

import json
import logging
from typing import Protocol

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)


class Commander(Protocol):
    def set_speed(self, speed: float) -> None: ...


class MqttCommander:
    def __init__(self, host: str, port: int, speed_topic: str) -> None:
        self.speed_topic = speed_topic
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="backend")
        self.client.connect_async(host, port, keepalive=30)  # 브로커가 늦게 떠도 알아서 다시 붙는다
        self.client.loop_start()

    def set_speed(self, speed: float) -> None:
        if not self.client.is_connected():
            raise ConnectionError("MQTT 브로커에 연결되지 않음")
        info = self.client.publish(self.speed_topic, json.dumps({"speed": speed}), qos=1)
        info.wait_for_publish(timeout=3)

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()
