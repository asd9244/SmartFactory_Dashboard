"""오류 기록 보내기(errlog.py, 결정 0029): 수준 거르기, 같은 문장 참기, 브로커에 붙기 전 들고 있기, 예외 내용."""
from __future__ import annotations

import json
import logging

from simulator import errlog


class FakeClient:
    def __init__(self):
        self.connected, self.sent = False, []

    def is_connected(self):
        return self.connected

    def loop_stop(self):
        pass

    def publish(self, topic, payload, qos):
        self.sent.append((topic, json.loads(payload)))

        class Info:
            def wait_for_publish(self, timeout):
                pass
        return Info()


def make(quiet_s=60):
    c = FakeClient()
    h = errlog.MqttLogHandler("simulator", errlog.log_topic("plant1"), "", 0, quiet_s=quiet_s, max_pending=3, client=c)
    h.setLevel(logging.WARNING)
    lg = logging.getLogger(f"t{id(h)}")
    lg.propagate, lg.level = False, logging.DEBUG
    lg.addHandler(h)
    return c, h, lg


def test_holds_until_connected_and_keeps_only_latest():
    c, h, lg = make()
    lg.info("정보는 남기지 않는다")
    for i in range(5):
        lg.warning("경고 %d", i)        # 숫자만 다른 같은 문장 틀: 첫 번째만 보내고 나머지는 참는다
    lg.error("오류 A")
    assert c.sent == []
    c.connected = True
    lg.error("오류 B")
    msgs = [b["message"] for _, b in c.sent]
    assert msgs == ["경고 0", "오류 A", "오류 B"]
    assert all(t == "factory/plant1/sys/log" for t, _ in c.sent)


def test_same_message_within_quiet_time_is_counted_not_sent():
    c, h, lg = make(quiet_s=0.2)
    c.connected = True
    for _ in range(4):
        lg.warning("MQTT 연결 실패: %s", "끊김")
    assert len(c.sent) == 1
    h.last[(lg.name, "MQTT 연결 실패: %s")][0] -= 1.0   # 참는 시간이 지난 것처럼
    lg.warning("MQTT 연결 실패: %s", "끊김")
    assert [b["repeat"] for _, b in c.sent] == [0, 3]


def test_exception_detail_and_fields():
    c, h, lg = make()
    c.connected = True
    try:
        1 / 0
    except ZeroDivisionError:
        lg.exception("계산 실패")
    b = c.sent[0][1]
    assert b["level"] == "ERROR" and b["service"] == "simulator" and "ZeroDivisionError" in b["detail"]
    assert b["real_ts"].endswith("+00:00")


def test_install_without_broker_env_does_nothing(monkeypatch):
    monkeypatch.delenv("MQTT_HOST", raising=False)
    assert errlog.install("simulator") is None
