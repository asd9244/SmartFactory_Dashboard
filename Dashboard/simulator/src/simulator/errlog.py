"""오류 기록(7일차, 결정 0029): 서비스마다 경고·오류 로그를 MQTT(factory/<site>/sys/log)로 보내고, 수집기가 DB(error_log)에 쓴다.

- 화면(제어 탭 "최근 오류·경고")에서 터미널 없이 본다. 컨테이너 로그(docker logs)에도 그대로 남는다.
- 같은 곳에서 같은 문장이 quiet_s초 안에 또 나오면 보내지 않고 세었다가, 다음에 보낼 때 "그사이 n번 더"로 붙인다
  (다시 붙기 재시도처럼 1초마다 나는 경고가 표를 덮지 않게).
- 브로커에 아직 못 붙었으면 최근 max_pending개를 들고 있다가 붙으면 보낸다(시작할 때 난 경고도 남게).
- 공장 결과와 무관하다(설정 errlog 절은 설정 지문에서 뺀다).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

DEFAULTS = {"level": "WARNING", "quiet_s": 60, "keep_days": 30, "max_pending": 200}


def settings(raw: dict | None) -> dict:
    return {**DEFAULTS, **((raw or {}).get("errlog") or {})}


def log_topic(site: str) -> str:
    return f"factory/{site}/sys/log"


class MqttLogHandler(logging.Handler):
    def __init__(self, service: str, topic: str, host: str, port: int, quiet_s: float = 60, max_pending: int = 200,
                 client: mqtt.Client | None = None) -> None:
        super().__init__()
        self.service, self.topic, self.quiet_s = service, topic, quiet_s
        self.lock2 = threading.Lock()
        self.last: dict[tuple, list] = {}            # (logger, 문장 틀) -> [마지막으로 보낸 때, 그 뒤 참은 수]
        self.pending: deque = deque(maxlen=max_pending)
        self.client = client
        if client is None:
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"log-{service}-{os.getpid()}")
            self.client.on_connect = lambda *_: self._flush()
            self.client.connect_async(host, port, keepalive=30)
            self.client.loop_start()

    def body(self, record: logging.LogRecord, repeat: int) -> dict:
        detail = None
        if record.exc_info:
            detail = "".join(traceback.format_exception(*record.exc_info))[-4000:]
        return {"real_ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                "service": self.service, "level": record.levelname, "logger": record.name,
                "message": record.getMessage()[:1000], "detail": detail, "repeat": repeat}

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("paho"):
            return   # 보내는 길 자체의 로그는 보내지 않는다(돌고 도는 것 막기)
        try:
            key = (record.name, str(record.msg))
            now = time.monotonic()
            with self.lock2:
                last = self.last.get(key)
                if last is not None and now - last[0] < self.quiet_s:
                    last[1] += 1
                    return
                repeat = last[1] if last else 0
                self.last[key] = [now, 0]
                self.pending.append(self.body(record, repeat))
            self._flush()
        except Exception:   # noqa: BLE001 - 로그를 보내다 서비스가 멈추면 안 된다
            self.handleError(record)

    def _flush(self) -> list:
        if not self.client.is_connected():
            return []
        with self.lock2:
            items = list(self.pending)
            self.pending.clear()
        return [self.client.publish(self.topic, json.dumps(b, ensure_ascii=False), qos=1) for b in items]

    def close(self) -> None:
        """끝나는 서비스(과거 데이터 생성)는 남은 것을 보내고 닫는다."""
        for info in self._flush():
            info.wait_for_publish(timeout=2)
        if self.client is not None:
            self.client.loop_stop()
        super().close()


def install(service: str, cfg=None) -> MqttLogHandler | None:
    """서비스 시작 때 부른다: 루트 로거에 붙인다. MQTT_HOST가 없으면(시험·로컬 실행) 붙이지 않는다."""
    host = os.environ.get("MQTT_HOST")
    if not host:
        return None
    if cfg is None:
        from . import config
        cfg = config.load()
    s = settings(cfg.raw)
    h = MqttLogHandler(service, log_topic(cfg.uns["site"]), host, int(os.environ.get("MQTT_PORT", "1883")),
                       float(s["quiet_s"]), int(s["max_pending"]))
    h.setLevel(getattr(logging, str(s["level"]).upper(), logging.WARNING))
    logging.getLogger().addHandler(h)
    logging.getLogger("uvicorn").addHandler(h)   # uvicorn 로거는 루트로 올라가지 않는다(API 처리 중 예외가 여기에 남는다)
    import atexit
    atexit.register(h.close)
    return h
