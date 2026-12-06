"""config/factory.yaml을 읽어 다른 모듈이 쓰기 쉬운 형태로 바꾼다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PATH = Path(os.environ.get("FACTORY_CONFIG", Path(__file__).parents[3] / "config" / "factory.yaml"))


@dataclass(frozen=True)
class Shift:
    name: str
    start_min: int  # 하루 중 시작 분 (06:00 -> 360)
    minutes: int


@dataclass(frozen=True)
class MachineConfig:
    id: str
    process: str
    sensors: dict[str, dict[str, Any]]  # 공정별 센서 설정(sensor_profiles)


@dataclass(frozen=True)
class FactoryConfig:
    seed: int
    start_time: datetime
    speed_default: float
    speed_options: list[float]
    sensor_interval_min: int
    clock_interval_min: int
    uns: dict[str, str]
    handover_min: int
    shifts: list[Shift]
    processes: list[str]
    products: dict[str, dict[str, Any]]
    machines: list[MachineConfig]
    raw: dict[str, Any] = field(repr=False, default_factory=dict)
    history_days: float = 0.0   # 과거 데이터 일수. start_time(시뮬레이션 0분) = 실시간 시작 - history_days

    @property
    def live_start(self) -> datetime:
        """실시간 모드가 시작하는 공장 시각(설정 파일의 start_time)."""
        return self.start_time + timedelta(days=self.history_days)

    def factory_time(self, t_min: float) -> datetime:
        """시뮬레이션 시각(분) -> 공장 시각."""
        return self.start_time + timedelta(minutes=t_min)

    def machine(self, machine_id: str) -> MachineConfig | None:
        return next((m for m in self.machines if m.id == machine_id), None)

    def std_time(self, product: str, process: str) -> float:
        """표준 가공 시간(분/개)."""
        return float(self.products[product]["times"][process])

    def minutes_of(self, ts: datetime) -> float:
        """공장 시각 -> 시뮬레이션 시각(분)."""
        return (ts - self.start_time).total_seconds() / 60


def _hhmm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def parse(raw: dict[str, Any]) -> FactoryConfig:
    days = float((raw.get("history") or {}).get("days", 0))
    return FactoryConfig(
        seed=int(raw["seed"]),
        # 시뮬레이션 0분 = 과거 데이터의 시작. 설정 파일의 start_time은 실시간이 시작하는 시각이다
        start_time=datetime.fromisoformat(raw["start_time"]) - timedelta(days=days),
        history_days=days,
        speed_default=float(raw["speed"]["default"]),
        speed_options=[float(x) for x in raw["speed"]["options"]],
        sensor_interval_min=int(raw["sensor_interval_min"]),
        clock_interval_min=int(raw["clock_interval_min"]),
        uns=dict(raw["uns"]),
        handover_min=int(raw.get("handover_min", 0)),
        shifts=[Shift(s["name"], _hhmm(s["start"]), int(s["hours"] * 60)) for s in raw["shifts"]],
        processes=list(raw["processes"]),
        products=dict(raw["products"]),
        machines=[
            MachineConfig(m["id"], m["process"], dict(raw["sensor_profiles"][m["process"]]))
            for m in raw["machines"]
        ],
        raw=raw,
    )


def load(path: str | Path | None = None) -> FactoryConfig:
    with open(path or DEFAULT_PATH, encoding="utf-8") as f:
        return parse(yaml.safe_load(f))
