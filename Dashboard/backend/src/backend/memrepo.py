"""메모리 저장소: PgRepo와 같은 인터페이스(MES가 쓰는 부분)를 DB 없이 메모리로.

과거 데이터 생성, 예지보전 평가, 보전 정책 비교(그리고 6일차 디지털 트윈)에서
3일차 MES·ERP 코드(service.py)를 그대로 쓰려고 만든다. 진행 상황은 PgRepo처럼 따로 적지 않고
시뮬레이터 이벤트(ingest)에서 센다. PgRepo와 결과가 같은지는 test_memrepo_pg.py로 확인한다.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime

from simulator.config import FactoryConfig
from simulator.core import MachineEvent

from .erp import OrderGoods
from .mes import LotPlan, Order, WorkOrderPlan


class MemRepo:
    def __init__(self, cfg: FactoryConfig) -> None:
        self.cfg = cfg
        self.orders: dict[str, dict] = {}
        self.lots: dict[str, dict] = {}
        self.lots_by_order: dict[str, list[str]] = {}
        self.wos: dict[str, dict] = {}
        self.purchases: dict[str, dict] = {}
        # 이벤트에서 센 진행 상황
        self.lot_insp: dict[str, list] = {}          # lot_id -> [검사 수, 합격 수, 마지막 검사 시각]
        self.order_pass_ts: dict[str, list[datetime]] = {}
        self.wo_prog: dict[str, dict] = {}           # wo_id -> {produced, started, done_ts}
        self.machine_state: dict[str, tuple[datetime, str, str | None]] = {}
        self.machine_product: dict[str, str] = {}
        self._open_wos: set[str] = set()
        self.runs: list[dict] = []                   # 재스케줄 기록(schedule_run)

    # ---- 시뮬레이터 이벤트(수집기 + DB 역할) ----
    def ingest(self, e: MachineEvent) -> None:
        ts = self.cfg.factory_time(e.t)
        d = e.data
        if e.type == "part_done":
            p = self.wo_prog.setdefault(d["wo_id"], {"produced": 0, "started": False, "done_ts": None})
            p["produced"] += 1
            if "pass" in d:
                li = self.lot_insp.setdefault(d["lot_id"], [0, 0, None])
                li[0] += 1
                li[2] = ts if li[2] is None or ts > li[2] else li[2]
                if d["pass"]:
                    li[1] += 1
                    lot = self.lots.get(d["lot_id"])
                    if lot:
                        self.order_pass_ts.setdefault(lot["order_id"], []).append(ts)
        elif e.type == "wo_start":
            p = self.wo_prog.setdefault(d["wo_id"], {"produced": 0, "started": False, "done_ts": None})
            p["started"] = True
            w = self.wos.get(d["wo_id"])
            if w:
                self.machine_product[e.machine] = w["product"]
        elif e.type == "wo_done":
            p = self.wo_prog.setdefault(d["wo_id"], {"produced": 0, "started": False, "done_ts": None})
            if p["done_ts"] is None:
                p["done_ts"] = ts
            self._open_wos.discard(d["wo_id"])
        elif e.type == "state":
            self.machine_state[e.machine] = (ts, d["state"], d.get("cause"))

    # ---- ERP·MES 쓰기 ----
    def order_exists(self, order_id: str) -> bool:
        return order_id in self.orders

    def count_orders_like(self, prefix: str) -> int:
        return sum(1 for k in self.orders if k.startswith(prefix))

    def insert_orders(self, orders: list[tuple[Order, int, str]], lots: list[LotPlan],
                      shipped: dict[str, datetime] | None = None) -> None:
        shipped = shipped or {}
        for o, alloc, src in orders:
            if o.order_id in self.orders:
                raise ValueError(f"주문 중복: {o.order_id}")
            self.orders[o.order_id] = {"order_id": o.order_id, "customer": o.customer, "product": o.product,
                                       "qty": o.qty, "due_ts": o.due_ts, "created_ts": o.created_ts,
                                       "source": src, "allocated": alloc, "shipped_ts": shipped.get(o.order_id)}
        self.insert_lots(lots)

    def insert_lots(self, lots: list[LotPlan]) -> None:
        for lt in lots:
            self.lots[lt.lot_id] = {"lot_id": lt.lot_id, "order_id": lt.order_id, "product": lt.product,
                                    "qty": lt.qty, "material_lot": None, "created_ts": lt.created_ts,
                                    "kind": lt.kind, "material": lt.material, "issued_ts": None}
            self.lots_by_order.setdefault(lt.order_id, []).append(lt.lot_id)

    def lot_count(self, order_id: str, kind: str) -> int:
        return sum(1 for lid in self.lots_by_order.get(order_id, []) if self.lots[lid]["kind"] == kind)

    def order_goods(self) -> list[OrderGoods]:
        out = []
        for o in sorted(self.orders.values(), key=lambda o: (o["created_ts"], o["order_id"])):
            lids = self.lots_by_order.get(o["order_id"], [])
            good = sum(self.lot_insp.get(lid, (0, 0))[1] for lid in lids)
            all_insp = bool(lids) and all(self.lot_insp.get(lid, (0,))[0] >= self.lots[lid]["qty"] for lid in lids)
            out.append(OrderGoods(o["order_id"], o["product"], o["qty"], o["allocated"], good, all_insp,
                                  o["shipped_ts"] is not None))
        return out

    def nth_pass_ts(self, order_id: str, n: int) -> datetime | None:
        ts = sorted(self.order_pass_ts.get(order_id, []))
        return ts[n - 1] if 0 < n <= len(ts) else None

    def ship(self, order_id: str, ts: datetime) -> None:
        o = self.orders[order_id]
        if o["shipped_ts"] is None:
            o["shipped_ts"] = ts

    def allocate(self, order_id: str, add: int) -> None:
        self.orders[order_id]["allocated"] += add

    def ensure_purchase(self, po_id: str, material: str, qty: int, ordered: datetime, due: datetime,
                        received: datetime | None = None) -> None:
        self.purchases.setdefault(po_id, {"po_id": po_id, "material": material, "qty": qty, "ordered_ts": ordered,
                                          "due_ts": due, "received_ts": received})

    def count_purchases(self, material: str) -> int:
        return sum(1 for p in self.purchases.values() if p["material"] == material)

    def receive_due(self, now: datetime) -> int:
        n = 0
        for p in self.purchases.values():
            if p["received_ts"] is None and p["due_ts"] <= now:
                p["received_ts"] = p["due_ts"]
                n += 1
        return n

    def material_status(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for p in self.purchases.values():
            d = out.setdefault(p["material"], {"received": 0, "on_order": 0, "issued": 0, "waiting": 0, "incoming": []})
            if p["received_ts"] is not None:
                d["received"] += p["qty"]
            else:
                d["on_order"] += p["qty"]
                d["incoming"].append((p["due_ts"], p["qty"]))
        for lt in self.lots.values():
            d = out.setdefault(lt["material"], {"received": 0, "on_order": 0, "issued": 0, "waiting": 0, "incoming": []})
            d["issued" if lt["issued_ts"] is not None else "waiting"] += lt["qty"]
        for d in out.values():
            d["incoming"].sort(key=lambda x: x[0])
            d["stock"] = d["received"] - d["issued"]
        return out

    def receipts(self, material: str) -> list[tuple[str, int]]:
        rows = [p for p in self.purchases.values() if p["material"] == material and p["received_ts"] is not None]
        return [(p["po_id"], p["qty"]) for p in sorted(rows, key=lambda p: (p["received_ts"], p["po_id"]))]

    def waiting_lots(self) -> list[LotPlan]:
        rows = sorted((lt for lt in self.lots.values() if lt["issued_ts"] is None),
                      key=lambda lt: (lt["created_ts"], lt["lot_id"]))
        return [LotPlan(r["lot_id"], r["order_id"], r["product"], r["qty"], "", r["created_ts"], r["kind"],
                        r["material"]) for r in rows]

    def issue(self, lot_id: str, material_lot: str, ts: datetime, wos: list[WorkOrderPlan]) -> None:
        lt = self.lots[lot_id]
        lt["issued_ts"], lt["material_lot"] = ts, material_lot
        for w in wos:
            self.wos[w.wo_id] = {"plan": w, "wo_id": w.wo_id, "lot_id": w.lot_id, "seq": w.seq,
                                 "machine_id": w.machine_id, "product": w.product, "qty": w.qty,
                                 "created_ts": w.created_ts, "dispatched_ts": None}
            self._open_wos.add(w.wo_id)

    def undispatched(self, limit: int = 500) -> list[tuple[WorkOrderPlan, str]]:
        rows = sorted((w for w in self.wos.values() if w["dispatched_ts"] is None),
                      key=lambda w: (w["created_ts"], w["lot_id"], w["seq"]))[:limit]
        return [(w["plan"], self.lots[w["lot_id"]]["material_lot"]) for w in rows]

    def mark_dispatched(self, wo_id: str, ts: datetime, received: bool = False) -> None:
        self.wos[wo_id]["dispatched_ts"] = ts
        self.wos[wo_id]["received_ts"] = ts if received else None

    def unreceived(self, limit: int = 500) -> list[tuple[WorkOrderPlan, str]]:
        rows = sorted((w for w in self.wos.values()
                       if w["dispatched_ts"] is not None and w.get("received_ts") is None),
                      key=lambda w: (w["dispatched_ts"], w["lot_id"], w["seq"]))[:limit]
        return [(w["plan"], self.lots[w["lot_id"]]["material_lot"]) for w in rows]

    def mark_received(self, wo_ids: list[str], ts: datetime) -> None:
        for i in wo_ids:
            w = self.wos.get(i)
            if w is not None and w["dispatched_ts"] is not None and w.get("received_ts") is None:
                w["received_ts"] = ts

    def update_plan(self, rows) -> None:
        for wid, m, a, b in rows:
            w = self.wos[wid]
            if w["dispatched_ts"] is None:
                w["machine_id"] = m
                w["plan"] = replace(w["plan"], machine_id=m, planned_start=a, planned_end=b)

    def insert_schedule_run(self, run: dict) -> None:
        self.runs.append(run)

    # ---- 납기 예측 재료 ----
    def machines_now(self) -> list[dict]:
        return [{"machine_id": m, "ts": ts, "state": st, "cause": cause, "product": self.machine_product.get(m)}
                for m, (ts, st, cause) in self.machine_state.items()]

    def open_wos(self) -> list[dict]:
        out = []
        for wid in self._open_wos:
            w = self.wos[wid]
            p = self.wo_prog.get(wid, {"produced": 0, "started": False})
            prev = self.wo_prog.get(f"{w['lot_id']}-{w['seq'] - 1}") if w["seq"] > 1 else None
            lt = self.lots[w["lot_id"]]
            disp = w["dispatched_ts"]
            key = ((0, disp) if disp is not None else (1, w["plan"].planned_start)) + (w["created_ts"], w["lot_id"], w["seq"])
            out.append({"wo_id": wid, "lot_id": w["lot_id"], "seq": w["seq"], "process": w["plan"].process,
                        "machine_id": w["machine_id"], "product": w["product"], "qty": w["qty"],
                        "issued_ts": lt["issued_ts"], "due_ts": self.orders[lt["order_id"]]["due_ts"],
                        "dispatched": disp is not None, "planned_start": w["plan"].planned_start,
                        "produced": p["produced"], "started": p["started"],
                        "prev_done": prev["done_ts"] if prev else None, "_key": key})
        out.sort(key=lambda r: r.pop("_key"))
        return out

    def open_order_lots(self) -> list[dict]:
        rows = []
        for lt in self.lots.values():
            if self.orders[lt["order_id"]]["shipped_ts"] is not None:
                continue
            ins = self.lot_insp.get(lt["lot_id"], (0, 0, None))
            rows.append({"lot_id": lt["lot_id"], "order_id": lt["order_id"], "product": lt["product"],
                         "qty": lt["qty"], "material": lt["material"], "issued_ts": lt["issued_ts"],
                         "created_ts": lt["created_ts"], "inspected": ins[0], "last_ts": ins[2]})
        return sorted(rows, key=lambda r: (r["created_ts"], r["lot_id"]))

    # ---- DB로 옮겨 쓸 때 ----
    def table_rows(self) -> dict[str, list[tuple]]:
        """표 이름 -> 행 목록(열 순서는 history_db.COLUMNS)."""
        return {
            "customer_order": [(o["order_id"], o["customer"], o["product"], o["qty"], o["due_ts"], o["created_ts"],
                                o["source"], o["allocated"], o["shipped_ts"]) for o in self.orders.values()],
            "purchase_order": [(p["po_id"], p["material"], p["qty"], p["ordered_ts"], p["due_ts"], p["received_ts"])
                               for p in self.purchases.values()],
            "product_lot": [(lt["lot_id"], lt["order_id"], lt["product"], lt["qty"], lt["material_lot"],
                             lt["created_ts"], lt["kind"], lt["material"], lt["issued_ts"]) for lt in self.lots.values()],
            "work_order": [(w["wo_id"], w["lot_id"], w["seq"], w["plan"].process, w["machine_id"], w["product"],
                            w["qty"], w["plan"].planned_start, w["plan"].planned_end, w["created_ts"],
                            w["dispatched_ts"], w.get("received_ts")) for w in self.wos.values()],
            "schedule_run": [(i, r["ts"], r["trigger"], r["method"], r["status"], r["n_ops"], r["tardy_min"],
                              r["setup_min"], r["objective"], json.dumps(r["items"], ensure_ascii=False))
                             for i, r in enumerate(self.runs, 1)],
        }
