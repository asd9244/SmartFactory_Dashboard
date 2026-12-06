"""MES·ERP 실시간 처리. 공장 시각을 보고 1초(현실)마다 아래를 차례로 한다.

1. 주문: 그날 08:00이 지났으면 ERP 주문을 낸다. 완제품 재고(여유 재고)가 있으면 먼저 끌어 쓰고,
   모자란 수량에 여유 수량 2%를 더해 LOT으로 나눈다(결정 0017). LOT은 "자재 대기"로 시작한다.
2. 입고: 입고 예정 시각이 지난 발주를 입고 처리한다.
3. 출하·보충: 양품이 주문 수량만큼 모이면 출하한다. LOT을 다 검사했는데도 모자라면
   여유 재고에서 채우고, 그래도 모자라면 보충 LOT을 만든다.
4. 자재 내주기·계획: 자재 대기 LOT을 먼저 만든 순서대로, 재고가 있으면 자재를 내주고 작업지시를 만든다.
   설비가 언제 비는지는 납기 예측으로 구한다. 고장 난 설비는 수리가 끝날 예상 시각부터 빈다(결정 0016).
5. 발주: 재고 위치(재고 + 입고 예정 - 자재 대기 수량)가 재주문점 아래면 발주한다.
6. 하달: 아직 보내지 못한 작업지시를 설비로 보낸다.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from simulator.config import FactoryConfig

from . import erp
from .mes import LotPlan, MachineLoad, Order, Planner
from .predict import Forecast, MachineNow, OpenWo, Wait, forecast

log = logging.getLogger(__name__)


@dataclass
class OrderForecast:
    order_id: str
    end: datetime | None        # 예상 완료(마지막 LOT 검사 끝)
    wait: Wait | None           # 가장 오래 기다리는 이유


class MesService:
    def __init__(self, cfg: FactoryConfig, repo, commander) -> None:
        self.cfg, self.repo, self.commander = cfg, repo, commander
        self.planner = Planner(cfg)
        self.process_of = {m.id: m.process for m in cfg.machines}
        faults = cfg.raw.get("faults") or {}
        self.repair_est = {k: sum(v["repair_hours"]) / 2 * 60 for k, v in faults.items() if "repair_hours" in v}
        self.repair_est |= {f"maint_{k}": v["hours"] * 60 for k, v in (faults.get("maintenance") or {}).items()}
        self._next_day = 0        # 아직 주문을 내지 않은 첫 날(재시작하면 0부터 다시 확인)
        self._stock_ready = False
        self._lock = threading.Lock()   # MES 주기와 화면의 주문 추가가 겹치지 않게

    # ---- 시각 ----
    def _min(self, ts: datetime) -> float:
        return self.cfg.minutes_of(ts)

    def _ts(self, t: float) -> datetime:
        return self.cfg.factory_time(t)

    # ---- 1. 주문 ----
    def ensure_initial_stock(self) -> None:
        if self._stock_ready:
            return
        for name, m in self.cfg.raw["materials"].items():
            st = self.cfg.start_time
            self.repo.ensure_purchase(f"PO-{m['code']}-0000", name, int(m["initial"]), st, st, st)
        self._stock_ready = True

    def _accept(self, orders: list[Order], source: str) -> None:
        """주문을 받는다: 여유 재고를 먼저 쓰고, 모자란 수량 + 여유 수량을 LOT으로."""
        free = erp.free_stock(self.repo.order_goods())
        overage = self.cfg.raw["orders"]["overage"]
        rows, lots, shipped = [], [], {}
        for o in orders:
            take = min(max(0, free.get(o.product, 0)), o.qty)
            free[o.product] = free.get(o.product, 0) - take
            rows.append((o, take, source))
            lots += erp.lots_for(self.cfg, o.order_id, o.product, erp.make_qty(o.qty - take, overage), o.created_ts)
            if take >= o.qty:
                shipped[o.order_id] = o.created_ts      # 재고만으로 바로 출하
        self.repo.insert_orders(rows, lots, shipped)

    def release_due_orders(self, now: datetime) -> int:
        """주문 시각이 지난 날의 ERP 주문을 아직 안 냈으면 낸다. 같은 날을 두 번 내지 않는다(주문 ID가 날짜로 정해짐)."""
        made = 0
        while True:
            release, orders = erp.orders_for_day(self.cfg, self._next_day)
            if release > now:
                return made
            if orders and not self.repo.order_exists(orders[0].order_id):
                self._accept(orders, "erp")
                made += len(orders)
                log.info("ERP 주문 %d건 (%s)", len(orders), release.date())
            self._next_day += 1

    def add_order(self, now: datetime, customer: str, product: str, qty: int, due_days: float) -> str:
        """제어 화면에서 주문 추가. 지금 공장 시각에 들어온 주문으로 본다."""
        with self._lock:
            prefix = f"M{now:%Y%m%d}-"
            oid = f"{prefix}{self.repo.count_orders_like(prefix) + 1:02d}"
            self._accept([Order(oid, customer, product, qty, now + timedelta(days=due_days), now)], "manual")
            return oid

    # ---- 3. 출하·보충 ----
    def ship_and_make_up(self, now: datetime) -> None:
        goods = self.repo.order_goods()
        free = erp.free_stock(goods)
        overage = self.cfg.raw["orders"]["overage"]
        for o in goods:
            if o.shipped:
                continue
            if erp.ready_to_ship(o):
                need = o.qty - o.allocated
                ts = self.repo.nth_pass_ts(o.order_id, need) if need > 0 else None
                self.repo.ship(o.order_id, ts or now)
                continue
            short = erp.shortfall(o)
            if short <= 0:
                continue
            take = min(max(0, free.get(o.product, 0)), short)
            if take:
                self.repo.allocate(o.order_id, take)
                free[o.product] -= take
            if take >= short:
                self.repo.ship(o.order_id, now)
                continue
            n = self.repo.lot_count(o.order_id, "makeup")
            lots = erp.lots_for(self.cfg, o.order_id, o.product, erp.make_qty(short - take, overage), now,
                                kind="makeup", start_no=n + 1)
            self.repo.insert_lots(lots)
            log.info("보충 LOT %s: %s 부족 %d개", ", ".join(lt.lot_id for lt in lots), o.order_id, short - take)

    # ---- 4. 자재 내주기·계획 ----
    def forecast_now(self, now: datetime) -> Forecast:
        machines = [MachineNow(r["machine_id"], r["state"], self._min(r["ts"]), r["cause"], r["product"])
                    for r in self.repo.machines_now()]
        known = {m.id for m in machines}
        machines += [MachineNow(m.id, None, self._min(now)) for m in self.cfg.machines if m.id not in known]
        wos = []
        for r in self.repo.open_wos():
            ready = r["prev_done"] if r["seq"] > 1 else r["issued_ts"]
            wos.append(OpenWo(r["wo_id"], r["lot_id"], r["seq"], r["machine_id"], r["product"], r["qty"],
                              r["produced"], r["started"], self._min(ready) if ready else None))
        return forecast(self._min(now), machines, wos, self.planner.cal, self.cfg.std_time, self.process_of,
                        self.planner.setup_est, self.repair_est)

    def _loads(self, fc: Forecast) -> dict[str, MachineLoad]:
        return {m: MachineLoad(fc.machine_free[m], fc.machine_product.get(m)) for m in fc.machine_free}

    def issue_and_plan(self, now: datetime) -> int:
        waiting = self.repo.waiting_lots()
        if not waiting:
            return 0
        mats = self.repo.material_status()
        loads = None
        blocked: set[str] = set()
        issued = 0
        for lot in waiting:
            st = mats.get(lot.material)
            if lot.material in blocked or st is None or st["stock"] < lot.qty:
                blocked.add(lot.material)          # 먼저 만든 LOT이 자재를 기다리면 뒤 LOT도 기다린다
                continue
            if loads is None:
                loads = self._loads(self.forecast_now(now))
            wos = self.planner.plan_lot(lot, now, loads)
            self.repo.issue(lot.lot_id, self._material_lot(lot.material, st["issued"]), now, wos)
            st["stock"] -= lot.qty
            st["issued"] += lot.qty
            issued += 1
        return issued

    def _material_lot(self, material: str, issued_before: int) -> str:
        """먼저 들어온 환봉부터 쓴다: 지금까지 내준 수량 다음 개가 든 입고 LOT."""
        cum = 0
        receipts = self.repo.receipts(material)
        for po_id, qty in receipts:
            cum += qty
            if cum > issued_before:
                return po_id
        return receipts[-1][0] if receipts else ""

    # ---- 5. 발주 ----
    def reorder(self, now: datetime) -> int:
        made = 0
        mats = self.repo.material_status()
        for name, m in self.cfg.raw["materials"].items():
            st = mats.get(name, {"stock": 0, "on_order": 0, "waiting": 0})
            position = st["stock"] + st["on_order"] - st["waiting"]
            for _ in range(erp.reorders(position, m["reorder_point"], m["order_qty"])):
                n = self.repo.count_purchases(name)
                self.repo.ensure_purchase(f"PO-{m['code']}-{n:04d}", name, m["order_qty"], now,
                                          now + timedelta(days=m["lead_days"]))
                made += 1
                log.info("발주 %s %d개 (재고 위치 %d < 재주문점 %d)", name, m["order_qty"], position, m["reorder_point"])
                position += m["order_qty"]
        return made

    # ---- 6. 하달 ----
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
        with self._lock:
            self.ensure_initial_stock()
            self.release_due_orders(now)
            self.repo.receive_due(now)
            self.ship_and_make_up(now)
            self.issue_and_plan(now)
            self.reorder(now)
            self.dispatch(now)

    # ---- 화면용: 주문별 납기 예측 ----
    def order_forecasts(self, now: datetime) -> dict[str, OrderForecast]:
        fc = self.forecast_now(now)
        lots = self.repo.open_order_lots()
        open_wos: dict[str, list[str]] = {}
        for wo_id in fc.wo:
            open_wos.setdefault(wo_id.rsplit("-", 1)[0], []).append(wo_id)
        last_seq = len(self.cfg.processes)
        # 자재 대기 LOT: 자재가 갖춰지는 시각부터 지금 배정 규칙으로 계획해 본다
        mats = self.repo.material_status()
        loads = self._loads(fc)
        by_mat: dict[str, list[dict]] = {}
        for lt in lots:
            if lt["issued_ts"] is None:
                by_mat.setdefault(lt["material"], []).append(lt)
        virtual: dict[str, tuple[float, Wait | None]] = {}
        now_min = self._min(now)
        for mat, mlots in by_mat.items():
            st = mats.get(mat, {"stock": 0, "incoming": []})
            lead = self.cfg.raw["materials"].get(mat, {}).get("lead_days", 0) * 1440
            readies = erp.material_ready(st["stock"], [(self._min(t), q) for t, q in st["incoming"]],
                                         [lt["qty"] for lt in mlots], now_min, lead)
            for lt, ready in zip(mlots, readies):
                plan = LotPlan(lt["lot_id"], lt["order_id"], lt["product"], lt["qty"], "", now)
                wos = self.planner.plan_lot(plan, now, loads, ready_min=ready)
                wait = Wait("material", mat, ready - now_min) if ready > now_min + 1e-6 else None
                virtual[lt["lot_id"]] = (self._min(wos[-1].planned_end), wait)
        out: dict[str, OrderForecast] = {}
        for lt in lots:
            oid = lt["order_id"]
            if lt["lot_id"] in virtual:
                end, wait = virtual[lt["lot_id"]]
            elif lt["inspected"] >= lt["qty"]:
                end, wait = self._min(lt["last_ts"]), None
            else:
                ids = open_wos.get(lt["lot_id"], [])
                last = f"{lt['lot_id']}-{last_seq}"
                if last not in fc.wo:
                    continue
                end = fc.wo[last].end
                waits = [fc.wo[w].wait for w in ids if fc.wo[w].wait]
                wait = max(waits, key=lambda w: w.minutes) if waits else None
            cur = out.get(oid)
            if cur is None or cur.end is None or end > self._min(cur.end):
                out[oid] = OrderForecast(oid, self._ts(end), wait if wait else (cur.wait if cur else None))
            elif wait and (cur.wait is None or wait.minutes > cur.wait.minutes):
                cur.wait = wait
        return out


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
