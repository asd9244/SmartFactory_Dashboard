"""MQTT 입출력. 핵심의 Sink를 MQTT 발행으로 바꾼다."""
from __future__ import annotations

import json
import logging
import time
import uuid

import paho.mqtt.client as mqtt

from .config import FactoryConfig
from .core import FaultCommand, MachineEvent, SensorReading, Truth, WorkOrder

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


def snapshot_cmd_topic(cfg: FactoryConfig) -> str:
    """디지털 트윈: 지금 상태 요약 요청 {"req": ID}. 답은 snapshot_topic으로."""
    return f"factory/{cfg.uns['site']}/sim/cmd/snapshot"


def snapshot_topic(cfg: FactoryConfig) -> str:
    return f"factory/{cfg.uns['site']}/sim/snapshot"


def truth_topic(cfg: FactoryConfig) -> str:
    return f"factory/{cfg.uns['site']}/sim/truth"


def fault_cmd_topic(cfg: FactoryConfig) -> str:
    return f"factory/{cfg.uns['site']}/sim/cmd/fault"


def parse_fault(payload: bytes) -> FaultCommand:
    d = json.loads(payload)
    return FaultCommand(cmd_id=str(d["cmd_id"]), machine=str(d["machine"]), kind=str(d["kind"]))


def workorder_cmd_topic(cfg: FactoryConfig, machine: str = "+") -> str:
    """작업지시 하달 토픽. machine을 비우면 모든 설비를 구독하는 와일드카드."""
    return machine_topic(cfg, machine, "cmd/workorder")


def workorder_ack_topic(cfg: FactoryConfig) -> str:
    """작업지시를 받았다는 확인 {"wo_id": ...}. 저널에 적은 뒤 보낸다. 백엔드는 이 확인이 없으면 다시 보낸다(결정 0033)."""
    return f"factory/{cfg.uns['site']}/sim/ack/workorder"


def parse_workorder(payload: bytes) -> WorkOrder:
    d = json.loads(payload)
    return WorkOrder(wo_id=str(d["wo_id"]), lot_id=str(d["lot_id"]), seq=int(d["seq"]), process=str(d["process"]),
                     machine=str(d["machine"]), product=str(d["product"]), qty=int(d["qty"]),
                     material_lot=str(d.get("material_lot", "")))


def make_client(client_id: str, clean_session: bool = True) -> mqtt.Client:
    """clean_session=False면 꺼져 있는 동안 온 QoS1 메시지를 브로커가 모아 뒀다가 다시 붙을 때 준다.
    그때는 수신 함수를 먼저 달고 나서 start로 붙어야 모아 둔 메시지를 놓치지 않는다."""
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=clean_session)
    client.max_queued_messages_set(0)  # 0 = 제한 없음
    return client


def start(client: mqtt.Client, host: str, port: int, retries: int = 60) -> mqtt.Client:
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


def connect(host: str, port: int, client_id: str, retries: int = 60) -> mqtt.Client:
    return start(make_client(client_id), host, port, retries)


class MqttSink:
    def __init__(self, client: mqtt.Client, cfg: FactoryConfig) -> None:
        self.client, self.cfg = client, cfg
        self.published = 0
        self.sensor_published = 0
        # 이벤트 고유 번호: 실행 ID + 순번. 수집기가 QoS1 중복 전달을 걸러 내는 데 쓴다.
        # 이어 돌리기를 하면 저널의 실행 ID를 쓰고, 순번도 다시 돌리며 똑같이 센다
        self.run_id = uuid.uuid4().hex[:8]
        self._event_seq = 0
        # 이 공장 시각보다 앞선 것은 발행하지 않는다(이어 돌리기 중, 이미 발행한 구간)
        self.mute_before = 0.0

    def _ts(self, t: float) -> str:
        return self.cfg.factory_time(t).isoformat()

    def _pub(self, topic: str, payload: dict, qos: int) -> None:
        self.client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos)
        self.published += 1

    def sensor(self, r: SensorReading) -> None:
        if r.t < self.mute_before:
            return
        self.sensor_published += 1
        self._pub(machine_topic(self.cfg, r.machine, r.metric), {"ts": self._ts(r.t), "value": r.value}, QOS_SENSOR)

    def event_payload(self, e: MachineEvent) -> dict:
        """설비 사건 내용. 이벤트 고유 번호는 지금 순번(_event_seq). OPC UA 경로도 같은 내용을 보낸다."""
        return {"ts": self._ts(e.t), "event_id": f"{self.run_id}-{self._event_seq}", "type": e.type, **e.data}

    def event(self, e: MachineEvent) -> None:
        self._event_seq += 1
        if e.t < self.mute_before:
            return
        self._pub(machine_topic(self.cfg, e.machine, "event"), self.event_payload(e), QOS_EVENT)

    def truth(self, t: Truth) -> None:
        if t.t < self.mute_before:
            return
        self._pub(truth_topic(self.cfg), {"ts": self._ts(t.t), "kind": t.kind, **t.data}, QOS_EVENT)

    def clock(self, t: float, speed: float) -> None:
        self._pub(clock_topic(self.cfg), {"ts": self._ts(t), "speed": speed}, QOS_SENSOR)
