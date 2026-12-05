"""MQTT 입출력. 핵심의 Sink를 MQTT 발행으로 바꾼다."""
from __future__ import annotations

import json
import logging
import time
import uuid

import paho.mqtt.client as mqtt

from .config import FactoryConfig
from .core import MachineEvent, SensorReading, Truth, WorkOrder

log = logging.getLogger(__name__)

QOS_SENSOR = 0   # 센서: 1분마다 새 값이 오므로 하나 잃어도 큰일 아님
QOS_EVENT = 1    # 이벤트: 상태 변화는 잃으면 안 됨


def machine_topic(cfg: FactoryConfig, machine: str, metric: str) -> str:
    u = cfg.uns
    return f"factory/{u['site']}/{u['area']}/{u['line']}/{machine}/{metric}"


def clock_topic(cfg: FactoryConfig) -> str:
    return f"factory/{cfg.uns['site']}/sim/clock"


def speed_cmd_topic(cfg: FactoryConfig) -> str:
    return f"factory/{cfg.uns['site']}/sim/cmd/speed"


def truth_topic(cfg: FactoryConfig) -> str:
    return f"factory/{cfg.uns['site']}/sim/truth"


def workorder_cmd_topic(cfg: FactoryConfig, machine: str = "+") -> str:
    """작업지시 하달 토픽. machine을 비우면 모든 설비를 구독하는 와일드카드."""
    return machine_topic(cfg, machine, "cmd/workorder")


def parse_workorder(payload: bytes) -> WorkOrder:
    d = json.loads(payload)
    return WorkOrder(wo_id=str(d["wo_id"]), lot_id=str(d["lot_id"]), seq=int(d["seq"]), process=str(d["process"]),
                     machine=str(d["machine"]), product=str(d["product"]), qty=int(d["qty"]),
                     material_lot=str(d.get("material_lot", "")))


def connect(host: str, port: int, client_id: str, retries: int = 60) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    client.max_queued_messages_set(0)  # 0 = 제한 없음
    for i in range(retries):
        try:
            client.connect(host, port, keepalive=30)
            break
        except OSError as e:
            log.warning("MQTT 연결 실패(%s), 재시도 %d/%d", e, i + 1, retries)
            time.sleep(1)
    else:
        raise RuntimeError(f"MQTT 브로커 {host}:{port}에 연결할 수 없음")
    client.loop_start()
    return client


class MqttSink:
    def __init__(self, client: mqtt.Client, cfg: FactoryConfig) -> None:
        self.client, self.cfg = client, cfg
        self.published = 0
        self.sensor_published = 0
        # 이벤트 고유 번호: 실행마다 다른 접두어 + 순번. 수집기가 QoS1 중복 전달을 걸러 내는 데 쓴다
        self.run_id = uuid.uuid4().hex[:8]
        self._event_seq = 0

    def _ts(self, t: float) -> str:
        return self.cfg.factory_time(t).isoformat()

    def _pub(self, topic: str, payload: dict, qos: int) -> None:
        self.client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos)
        self.published += 1

    def sensor(self, r: SensorReading) -> None:
        self.sensor_published += 1
        self._pub(machine_topic(self.cfg, r.machine, r.metric), {"ts": self._ts(r.t), "value": r.value}, QOS_SENSOR)

    def event(self, e: MachineEvent) -> None:
        self._event_seq += 1
        self._pub(machine_topic(self.cfg, e.machine, "event"),
                  {"ts": self._ts(e.t), "event_id": f"{self.run_id}-{self._event_seq}", "type": e.type, **e.data},
                  QOS_EVENT)

    def truth(self, t: Truth) -> None:
        self._pub(truth_topic(self.cfg), {"ts": self._ts(t.t), "kind": t.kind, **t.data}, QOS_EVENT)

    def clock(self, t: float, speed: float) -> None:
        self._pub(clock_topic(self.cfg), {"ts": self._ts(t), "speed": speed}, QOS_SENSOR)
