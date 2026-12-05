"""MQTT 토픽과 페이로드를 DB 행으로 바꾼다. 입출력 없음(테스트하기 쉽게)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class SensorRow:
    ts: datetime
    machine_id: str
    metric: str
    value: float


@dataclass(frozen=True)
class EventRow:
    ts: datetime
    machine_id: str
    event_type: str
    event_id: str
    wo_id: str | None
    lot_id: str | None
    data: dict[str, Any]


@dataclass(frozen=True)
class TruthRow:
    ts: datetime
    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class ClockRow:
    ts: datetime
    speed: float


Row = SensorRow | EventRow | ClockRow | TruthRow


def parse(topic: str, payload: bytes) -> Row | None:
    """factory/{site}/{area}/{line}/{machine}/{metric}, factory/{site}/sim/clock, factory/{site}/sim/truth.

    명령 토픽(.../cmd/...)과 모르는 토픽은 None.
    """
    parts = topic.split("/")
    if not parts or parts[0] != "factory" or "cmd" in parts:
        return None
    body = json.loads(payload)
    ts = datetime.fromisoformat(body.pop("ts"))
    if len(parts) == 4 and parts[2:] == ["sim", "clock"]:
        return ClockRow(ts, float(body["speed"]))
    if len(parts) == 4 and parts[2:] == ["sim", "truth"]:
        return TruthRow(ts, body.pop("kind"), body)
    if len(parts) == 6:
        machine, metric = parts[4], parts[5]
        if metric == "event":
            return EventRow(ts, machine, body.pop("type"), body.pop("event_id"),
                            body.get("wo_id"), body.get("lot_id"), body)
        return SensorRow(ts, machine, metric, float(body["value"]))
    return None
