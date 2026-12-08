"""과거 데이터 생성: 시뮬레이터 핵심 + 3일차 MES·ERP(service.py)를 MQTT·DB 없이 메모리에서 함께 돌린다.

실시간 모드와 같은 코드를 쓰고, 차이는 셋뿐이다.
- 저장소: PgRepo 대신 MemRepo(시뮬레이터 이벤트를 바로 받아 센다)
- 하달: MQTT 대신 공장에 바로 넣는다(DirectCommander). 넣은 시각과 내용을 저널처럼 남긴다
- 시간: 현실 1초마다가 아니라 공장 시간 tick_min분마다 MES를 돌린다. 그래서 같은 시드면 같은 결과

보전 정책(policy)을 끼우면 매 주기 끝에 불러 보전 명령을 낼 수 있게 한다(사후보전이면 없음).
같은 함수를 과거 데이터 생성(DB에 쓰기), 예지보전 평가, 보전 정책 비교에서 쓴다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from simulator import config
from simulator.config import FactoryConfig
from simulator.core import Factory, FaultCommand, MachineEvent, SensorReading, Truth, WorkOrder

from .memrepo import MemRepo
from .service import MesService

Command = WorkOrder | FaultCommand


class Policy(Protocol):
    def on_tick(self, t: float, factory: Factory, send: Callable[[str, str], bool]) -> None: ...


class TeeSink:
    """시뮬레이터 결과를 MemRepo(이벤트)와 다른 받는 곳들(DB 쓰기, 특징 계산 등)에 함께 넘긴다."""

    def __init__(self, repo: MemRepo, others=()) -> None:
        self.repo, self.others = repo, list(others)

    def sensor(self, r: SensorReading) -> None:
        for s in self.others:
            s.sensor(r)

    def event(self, e: MachineEvent) -> None:
        self.repo.ingest(e)
        for s in self.others:
            s.event(e)

    def truth(self, t: Truth) -> None:
        for s in self.others:
            s.truth(t)


class DirectCommander:
    """MQTT 하달 대신 공장에 바로 넣는다. 넣은 (공장 시각, 명령)을 순서대로 남긴다(실시간 저널과 같은 내용)."""

    def __init__(self, factory: Factory) -> None:
        self.factory = factory
        self.log: list[tuple[float, Command]] = []
        self._n = 0

    def send_work_order(self, machine_id: str, payload: dict) -> None:
        wo = WorkOrder(payload["wo_id"], payload["lot_id"], int(payload["seq"]), payload["process"],
                       payload["machine"], payload["product"], int(payload["qty"]), payload.get("material_lot", ""))
        if self.factory.submit(wo):
            self.log.append((self.factory.now, wo))

    def send_fault(self, payload: dict) -> bool:
        cmd = FaultCommand(payload["cmd_id"], payload["machine"], payload["kind"])
        ok = self.factory.inject(cmd)
        self.log.append((self.factory.now, cmd))   # 거절된 명령도 실시간처럼 남긴다(다시 돌려도 똑같이 거절)
        return ok

    def command(self, machine: str, kind: str) -> bool:
        """보전 정책이 쓰는 명령. 명령 ID는 순번이라 같은 시드면 같다."""
        self._n += 1
        return self.send_fault({"cmd_id": f"hist-{self._n}", "machine": machine, "kind": kind})


@dataclass
class HistoryRun:
    cfg: FactoryConfig
    repo: MemRepo
    factory: Factory
    commander: DirectCommander
    end_t: float
    stats: dict = field(default_factory=dict)


def history_config(cfg: FactoryConfig) -> FactoryConfig:
    """과거 데이터용 설정: 배정 방식만 history.scheduling_method로 바꾼다(없으면 그대로)."""
    method = (cfg.raw.get("history") or {}).get("scheduling_method")
    if not method:
        return cfg
    return config.parse({**cfg.raw, "scheduling": {**(cfg.raw.get("scheduling") or {}), "method": method}})


def simulate(cfg: FactoryConfig, days: float, sinks=(), policy: Policy | None = None,
             tick_min: float | None = None, progress: Callable[[float], None] | None = None) -> HistoryRun:
    """days일을 돌린다. sinks는 센서·이벤트·정답을 함께 받을 곳(sensor/event/truth 메서드)."""
    tick = float(tick_min or (cfg.raw.get("history") or {}).get("tick_min", 10))
    repo = MemRepo(cfg)
    factory = Factory(cfg, TeeSink(repo, sinks))
    commander = DirectCommander(factory)
    mes = MesService(cfg, repo, commander)
    end = days * 1440
    last_day = [-1]

    def daily(t: float) -> None:
        if progress and int(t // 1440) != last_day[0]:
            last_day[0] = int(t // 1440)
            progress(t)
    advance(cfg, factory, mes, commander, end, tick, policy, daily)
    return HistoryRun(cfg, repo, factory, commander, end)


def advance(cfg: FactoryConfig, factory: Factory, mes: MesService, commander: DirectCommander, end: float,
            tick: float, policy: Policy | None = None, progress: Callable[[float], None] | None = None) -> None:
    """공장을 end(공장 분)까지 tick분씩 돌리고, 매번 MES와 보전 정책을 부른다. 과거 데이터 생성과 디지털 트윈이 같이 쓴다."""
    t = factory.now
    while t < end - 1e-9:
        t = min(t + tick, end)
        factory.run_until(t)
        mes.tick(cfg.factory_time(t))
        if policy:
            policy.on_tick(t, factory, commander.command)
        if progress:
            progress(t)
