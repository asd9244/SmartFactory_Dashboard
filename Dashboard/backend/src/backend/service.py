"""MES·ERP 실시간 처리. 공장 시각을 보고 1초(현실)마다 아래를 차례로 한다.

1. 주문: 들어올 시각(08~18시 중 무작위)이 지난 ERP 주문을 낸다(결정 0035). 완제품 재고(여유 재고)가 있으면 먼저 끌어 쓰고,
   모자란 수량에 여유 수량 2%를 더해 LOT으로 나눈다(결정 0017). LOT은 "자재 대기"로 시작한다.
2. 입고: 입고 예정 시각이 지난 발주를 입고 처리한다.
3. 출하·보충: 양품이 주문 수량만큼 모이면 출하한다. LOT을 다 검사했는데도 모자라면
   여유 재고에서 채우고, 그래도 모자라면 보충 LOT을 만든다.
4. 자재 내주기·계획: 자재 대기 LOT을 먼저 만든 순서대로, 재고가 있으면 자재를 내주고 작업지시를 만든다.
   설비가 언제 비는지는 납기 예측으로 구한다. 고장 난 설비는 수리가 끝날 예상 시각부터 빈다(결정 0016).
5. 발주: 재고 위치(재고 + 입고 예정 - 자재 대기 수량)가 재주문점 아래면 발주한다.
6. 재스케줄(5일차): 새 LOT, 고장, 계획 보전(예지보전 경고), 사용자 요청이 있었으면 아직 보내지 않은
   작업지시의 순서와 설비를 다시 정한다(scheduler.py).
7. 하달: 설정 scheduling.method가 fifo면 만든 작업지시를 바로 다 보낸다(4일차까지의 방식).
   edd·cpsat이면 MES가 쥐고 있다가 설비마다 "보냈지만 아직 시작 안 한 작업"이 dispatch_ahead개보다 적을 때
   계획 순서대로 다음 하나를 보낸다. 앞 공정이 아직 안 보내졌으면 기다린다. 한 번 보낸 작업은 다시 계획하지 않는다.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from simulator.config import FactoryConfig

from . import erp
from .mes import LotPlan, MachineLoad, Order, Planner
from .predict import BREAKDOWN, MAINT, Forecast, MachineNow, OpenWo, Wait, forecast
from .scheduler import Op, solve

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
        self._next_day = 0        # 아직 주문을 다 내지 않은 첫 날(재시작하면 0부터 다시 확인)
        self._released: set[str] = set()   # 그날(_next_day) 이미 낸 주문 ID
        self._stock_ready = False
        self._lock = threading.Lock()   # MES 주기와 화면의 주문 추가가 겹치지 않게
        self.sched = cfg.raw.get("scheduling") or {}
        self.method = self.sched.get("method", "fifo")
        self.hold = self.method != "fifo"
        self.ahead = int(self.sched.get("dispatch_ahead", 1))
        # 결정 0033: 받았다는 확인을 주는 명령 담당(MQTT)이면 확인을 기다리고, 없으면 resend_s초(현실)마다 다시 보낸다.
        # 공장에 바로 넣는 명령 담당(과거 데이터·트윈·시험)은 보내자마자 받은 것으로 본다
        self._track = hasattr(commander, "take_received")
        self.resend_s = float(self.sched.get("dispatch_resend_s", 5))
        self._sent_at: dict[str, float] = {}   # 작업지시 ID -> 마지막으로 보낸 현실 시각(monotonic)
        self._mono = time.monotonic
        self._triggers: list[str] = []
        self._down: set[str] | None = None   # 고장·보전 중인 설비(새로 멈춘 설비를 찾는 데 쓴다)
        self.last_result = None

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
        """들어올 시각이 지난 ERP 주문을 아직 안 냈으면 낸다. 같은 주문을 두 번 내지 않는다(주문 ID가 날짜·순번으로 정해짐).
        한 날의 주문은 시각 순으로 나가므로, 그날 마지막 주문이 이미 있으면 그날은 다 낸 것이다."""
        made = 0
        while True:
            start, orders = erp.orders_for_day(self.cfg, self._next_day)
            if start > now:
                return made
            due = [o for o in orders if o.created_ts <= now and o.order_id not in self._released]
            whole_day = len(due) == len(orders) and not self._released
            if whole_day and orders and self.repo.order_exists(orders[-1].order_id):
                new = []
            else:
                new = [o for o in due if not self.repo.order_exists(o.order_id)]
            if new:
                self._accept(new, "erp")
                made += len(new)
                log.info("ERP 주문 %d건 (%s)", len(new), now)
            if len(due) + len(self._released) < len(orders):   # 그날 주문이 아직 남았다
                self._released.update(o.order_id for o in due)
                return made
            self._released.clear()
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
        return self._forecast(now, self.repo.open_wos())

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
        if issued and self.hold:
            self._triggers.append("new_lot")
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
    # ---- 6. 재스케줄 ----
    def request_reschedule(self, reason: str = "user") -> None:
        with self._lock:
            self._triggers.append(reason)

    def _watch_machines(self) -> None:
        """새로 고장 나거나 계획 보전에 들어간 설비가 있으면 재스케줄한다."""
        down = {r["machine_id"]: r["state"] for r in self.repo.machines_now() if r["state"] in (BREAKDOWN, MAINT)}
        if self._down is not None:
            for m, st in sorted(down.items()):
                if m not in self._down:
                    self._triggers.append(f"{'breakdown' if st == BREAKDOWN else 'maintenance'}:{m}")
        self._down = set(down)

    def reschedule(self, now: datetime, trigger: str) -> int:
        """아직 보내지 않은 작업지시를 다시 계획한다. 다시 계획한 작업지시 수를 돌려준다."""
        rows = self.repo.open_wos()
        movable = [r for r in rows if not r["dispatched"]]
        if not movable:
            return 0
        frozen = [r for r in rows if r["dispatched"]]
        fc = self._forecast(now, frozen)
        now_min = self._min(now)
        held = {r["wo_id"] for r in movable}
        last_seq = len(self.cfg.processes)
        ops = []
        for r in movable:
            pred = f"{r['lot_id']}-{r['seq'] - 1}"
            if r["seq"] == 1:
                ready = max(now_min, self._min(r["issued_ts"]))
            elif r["prev_done"] is not None:
                ready = max(now_min, self._min(r["prev_done"]))
            elif pred in held:
                ready = None
            else:
                ready = fc.wo[pred].end if pred in fc.wo else now_min
            ops.append(Op(r["wo_id"], r["lot_id"], r["seq"], r["product"],
                          tuple(self.planner.by_process[r["process"]]),
                          r["qty"] * self.cfg.std_time(r["product"], r["process"]),
                          self._min(r["due_ts"]), ready, r["seq"] == last_seq))
        res = solve(self.method, ops, now_min, self.planner.cal, fc.machine_free, fc.machine_product,
                    self.planner.setup_est, self.sched)
        self.repo.update_plan([(wid, sl.machine, self._ts(sl.start), self._ts(sl.end)) for wid, sl in res.slots.items()])
        lot_of = {r["wo_id"]: r for r in movable}
        items = [[wid, sl.machine, lot_of[wid]["lot_id"], lot_of[wid]["product"], self._ts(sl.start).isoformat(),
                  self._ts(sl.end).isoformat(), sl.setup] for wid, sl in sorted(res.slots.items(), key=lambda x: x[1].start)]
        self.repo.insert_schedule_run({"ts": now, "trigger": trigger, "method": self.method, "status": res.status,
                                       "n_ops": len(ops), "tardy_min": round(res.tardy_min, 1),
                                       "setup_min": round(res.setup_min, 1), "objective": round(res.objective, 2),
                                       "items": items})
        self.last_result = res
        return len(ops)

    def _forecast(self, now: datetime, rows: list[dict]) -> Forecast:
        machines = [MachineNow(r["machine_id"], r["state"], self._min(r["ts"]), r["cause"], r["product"])
                    for r in self.repo.machines_now()]
        known = {m.id for m in machines}
        machines += [MachineNow(m.id, None, self._min(now)) for m in self.cfg.machines if m.id not in known]
        wos = []
        for r in rows:
            ready = r["prev_done"] if r["seq"] > 1 else r["issued_ts"]
            wos.append(OpenWo(r["wo_id"], r["lot_id"], r["seq"], r["machine_id"], r["product"], r["qty"],
                              r["produced"], r["started"], self._min(ready) if ready else None))
        return forecast(self._min(now), machines, wos, self.planner.cal, self.cfg.std_time, self.process_of,
                        self.planner.setup_est, self.repair_est)

    # ---- 7. 하달 ----
    def dispatch(self, now: datetime) -> int:
        """아직 하달 못 한 작업지시를 설비로 보낸다. 보내지 못하면 다음 번에 다시 시도한다."""
        if self._track and not self._confirm_and_resend(now):
            return 0
        if self.hold:
            return self._dispatch_next(now)
        sent = 0
        for wo, material_lot in self.repo.undispatched():
            try:
                self.commander.send_work_order(wo.machine_id, wo.payload(material_lot))
            except (ConnectionError, RuntimeError, ValueError) as e:
                log.warning("작업지시 하달 실패(%s), 다음에 다시 시도: %s", wo.wo_id, e)
                break
            self._mark_sent(wo.wo_id, now)
            sent += 1
        return sent

    def _mark_sent(self, wo_id: str, now: datetime) -> None:
        self.repo.mark_dispatched(wo_id, now, received=not self._track)
        if self._track:
            self._sent_at[wo_id] = self._mono()

    def _confirm_and_resend(self, now: datetime) -> bool:
        """결정 0033: 받았다는 확인을 DB에 적고, 보낸 지 resend_s초가 지나도 확인이 없는 작업지시를 다시 보낸다.
        브로커만 받고 시뮬레이터에 닿지 못한 작업지시(브로커·시뮬레이터 재시작 사이)가 영원히 '보냄'으로 남아
        설비 대기열이 막히는 것을 막는다. 시뮬레이터는 같은 작업지시를 두 번 받으면 무시한다.
        브로커가 끊겨 다시 보내지 못하면 False(이번 주기에는 새로 보내지 않는다)."""
        got = self.commander.take_received()
        if got:
            self.repo.mark_received(sorted(got), now)
            for i in got:
                self._sent_at.pop(i, None)
        t = self._mono()
        for wo, ml in self.repo.unreceived():
            last = self._sent_at.get(wo.wo_id)
            if last is not None and t - last < self.resend_s:
                continue
            try:
                self.commander.send_work_order(wo.machine_id, wo.payload(ml))
            except (ConnectionError, RuntimeError, ValueError) as e:
                log.warning("작업지시 다시 보내기 실패(%s), 다음에 다시 시도: %s", wo.wo_id, e)
                return False
            if last is not None:   # 백엔드가 막 켜졌을 때(last 없음)는 조용히 다시 보낸다
                log.warning("작업지시 %s: 받았다는 확인이 %g초 없어 다시 보냄", wo.wo_id, self.resend_s)
            self._sent_at[wo.wo_id] = t
        return True

    def _dispatch_next(self, now: datetime) -> int:
        undisp = self.repo.undispatched()
        if not undisp:
            return 0
        rows = {r["wo_id"]: r for r in self.repo.open_wos()}
        queued: dict[str, int] = {}
        for r in rows.values():
            if r["dispatched"] and not r["started"]:
                queued[r["machine_id"]] = queued.get(r["machine_id"], 0) + 1
        by_m: dict[str, list] = {}
        for wo, ml in undisp:
            by_m.setdefault(wo.machine_id, []).append((wo, ml))
        sent = 0
        order = {p: i for i, p in enumerate(self.cfg.processes)}   # 앞 공정 설비부터(같은 주기에 앞 공정을 보내면 뒤도 보낼 수 있게)
        for m, lst in sorted(by_m.items(), key=lambda kv: (order.get(self.process_of.get(kv[0]), 99), kv[0])):
            lst.sort(key=lambda x: (x[0].planned_start, x[0].lot_id, x[0].seq))
            for wo, ml in lst:
                if queued.get(m, 0) >= self.ahead:
                    break
                pred = rows.get(f"{wo.lot_id}-{wo.seq - 1}")
                if wo.seq > 1 and pred is not None and not pred["dispatched"]:
                    break            # 계획 순서를 지킨다: 앞 공정이 아직 안 보내졌으면 이 설비는 기다린다
                try:
                    self.commander.send_work_order(m, wo.payload(ml))
                except (ConnectionError, RuntimeError, ValueError) as e:
                    log.warning("작업지시 하달 실패(%s), 다음에 다시 시도: %s", wo.wo_id, e)
                    return sent
                self._mark_sent(wo.wo_id, now)
                queued[m] = queued.get(m, 0) + 1
                pred_row = rows.get(wo.wo_id)
                if pred_row is not None:
                    pred_row["dispatched"] = True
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
            if self.hold:
                self._watch_machines()
                if self._triggers:
                    trig = ",".join(dict.fromkeys(self._triggers))
                    self._triggers = []
                    self.reschedule(now, trig)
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
