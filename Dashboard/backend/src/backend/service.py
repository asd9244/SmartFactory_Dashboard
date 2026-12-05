"""MES 실시간 처리: 공장 시각을 보고 임시 주문을 내고, 작업지시를 설비에 하달한다."""
from __future__ import annotations

import logging
import threading
from datetime import datetime

from simulator.config import FactoryConfig

from .mes import MachineLoad, Planner, lots_for_order, temp_orders_for_day

log = logging.getLogger(__name__)


class MesService:
    def __init__(self, cfg: FactoryConfig, repo, commander) -> None:
        self.cfg, self.repo, self.commander = cfg, repo, commander
        self.planner = Planner(cfg)

    def release_due_orders(self, now: datetime) -> int:
        """주문 시각이 지난 날의 임시 주문을 아직 안 냈으면 낸다. 같은 날을 두 번 내지 않는다(주문 ID가 날짜로 정해짐)."""
        made = 0
        day = 0
        while True:
            release, orders = temp_orders_for_day(self.cfg, day)
            if release > now:
                return made
            if orders and not self.repo.order_exists(orders[0].order_id):
                loads = {m: MachineLoad(self.cfg.minutes_of(end), prod)
                         for m, (end, prod) in self.repo.machine_loads().items()}
                lots, wos = [], []
                for o in orders:
                    for lot in lots_for_order(self.cfg, o):
                        lots.append(lot)
                        wos.extend(self.planner.plan_lot(lot, now, loads))
                self.repo.insert_plan(orders, lots, wos)
                made += len(orders)
                log.info("임시 주문 %d건 (%s) -> LOT %d개, 작업지시 %d개", len(orders), release.date(), len(lots), len(wos))
            day += 1

    def dispatch(self, now: datetime) -> int:
        """아직 하달 못 한 작업지시를 설비로 보낸다. 보내지 못하면 다음 번에 다시 시도한다."""
        sent = 0
        for wo, material_lot in self.repo.undispatched():
            try:
                self.commander.send_work_order(wo.machine_id, wo.payload(material_lot))
            except (ConnectionError, RuntimeError, ValueError) as e:
                log.warning("작업지시 하달 실패(%s), 다음에 다시 시도: %s", wo.wo_id, e)
                break
            self.repo.mark_dispatched(wo.wo_id, now)
            sent += 1
        return sent

    def tick(self, now: datetime) -> None:
        self.release_due_orders(now)
        self.dispatch(now)


def start_loop(service: MesService, clock, stop: threading.Event, interval_s: float = 1.0) -> threading.Thread:
    """interval_s(현실 초)마다 공장 시각을 읽어 tick을 부른다."""
    def loop():
        while not stop.is_set():
            try:
                row = clock()
                if row is not None:
                    service.tick(row[0])
            except Exception:   # noqa: BLE001 - 한 번 실패해도 다음 주기에 다시 한다
                log.exception("MES 처리 실패")
            stop.wait(interval_s)
    t = threading.Thread(target=loop, name="mes-loop", daemon=True)
    t.start()
    return t
