"""생산 흐름 화면 API(5-2, 결정 0024): 전체 흐름, 공정 상세, 주문 상세.

지연 위험 = 예상 완료(마지막 LOT 검사 끝)가 납기를 넘음. 막힘 = 한 단계에서 flow.blocked_wait_hours보다 오래 기다림.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request

from simulator.config import FactoryConfig

from .erp_api import _now, _wait, get_mes
from .flow import MATERIAL, SHIP, SHIPPED, Lot, build_lots, day_start, lead_stats, process_stats, since_days
from .mes_api import _tz, get_cfg, get_repo
from .predict import BREAKDOWN, MAINT

router = APIRouter(prefix="/api/flow")


def _settings(cfg: FactoryConfig) -> tuple[float, float]:
    f = cfg.raw.get("flow") or {}
    return float(f.get("blocked_wait_hours", 6)), float(f.get("stats_days", 7))


class _Ctx:
    """한 요청에서 쓰는 재료: 주문, LOT(지금 단계), 설비 상태, 예측."""

    def __init__(self, request: Request, r, mes, cfg: FactoryConfig, order_id: str | None = None,
                 with_forecast: bool = True) -> None:
        self.r, self.mes, self.cfg, self.tz = r, mes, cfg, _tz(request)
        self.now = _now(r)
        self.blocked_h, days = _settings(cfg)
        self.since = since_days(self.now, days)
        self.today = day_start(self.now, self.tz)
        self.orders = r.flow_orders(self.since, order_id)
        self.order = {o["order_id"]: o for o in self.orders}
        self.lots = build_lots(r.flow_lots(self.since, order_id), r.flow_wos(self.since, order_id),
                               {o["order_id"]: o["shipped_ts"] for o in self.orders})
        self.machines = {m["machine_id"]: m for m in r.machines_now()}
        self.fc = mes.forecast_now(self.now) if with_forecast else None
        self.ofc = mes.order_forecasts(self.now) if with_forecast else {}

    def t(self, dt: datetime | None) -> datetime | None:
        return dt.astimezone(self.tz) if dt else None

    def ts(self, minutes: float | None) -> datetime | None:
        return self.t(self.mes._ts(minutes)) if minutes is not None else None

    def risk(self, order_id: str) -> tuple[bool, datetime | None, float | None]:
        """(지연 위험인지, 예상 완료, 납기보다 늦는 시간)."""
        f = self.ofc.get(order_id)
        o = self.order.get(order_id)
        if f is None or f.end is None or o is None or o["shipped_ts"] is not None:
            return False, None, None
        late = (f.end - o["due_ts"]).total_seconds() / 3600
        return late > 0, f.end, round(late, 2)

    def down(self, machine: str) -> dict | None:
        m = self.machines.get(machine)
        if m is None or m["state"] not in (BREAKDOWN, MAINT):
            return None
        until = self.fc.repair_until.get(machine) if self.fc else None
        return {"machine": machine, "state": m["state"], "cause": m["cause"], "since": self.t(m["ts"]),
                "until": self.ts(until)}

    def incoming(self) -> dict[str, list[tuple[datetime, int]]]:
        return {k: v["incoming"] for k, v in self.r.material_status().items()}

    def reason(self, lot: Lot, incoming: dict) -> dict:
        """기다리는 이유: 설비 고장·보전, 자재 입고, 앞 LOT."""
        if lot.stage == MATERIAL:
            inc = incoming.get(lot.material) or []
            return {"kind": "material", "where": lot.material, "until": self.t(inc[0][0]) if inc else None}
        m = lot.step.machine
        d = self.down(m)
        if d:
            return {"kind": "breakdown" if d["state"] == BREAKDOWN else "maintenance", "where": m, "until": d["until"]}
        ahead = sum(1 for x in self.lots if x.step is not None and x.step.machine == m and x is not lot
                    and (x.running or x.step.planned_start < lot.step.planned_start))
        return {"kind": "queue", "where": m, "ahead": ahead}

    def lot_brief(self, lot: Lot) -> dict:
        o = self.order[lot.order_id]
        risk = self.risk(lot.order_id)[0]
        return {"lot_id": lot.lot_id, "order_id": lot.order_id, "product": lot.product, "qty": lot.qty,
                "lot_kind": lot.kind, "stage": lot.stage, "running": lot.running, "since": self.t(lot.since),
                "wait_hours": round(lot.wait_hours(self.now), 2), "blocked": lot.blocked(self.now, self.blocked_h),
                "risk": risk, "due": self.t(o["due_ts"]),
                "machine": lot.step.machine if lot.step else None,
                "planned_start": self.t(lot.step.planned_start) if lot.step else None}


def _bottleneck(stats: dict[str, dict]) -> str | None:
    waits = {p: s["avg_wait_hours"] for p, s in stats.items() if s["avg_wait_hours"] is not None}
    return max(waits, key=waits.get) if waits else None


@router.get("")
def overview(request: Request, r=Depends(get_repo), mes=Depends(get_mes), cfg=Depends(get_cfg)):
    c = _Ctx(request, r, mes, cfg)
    pstats = process_stats(c.lots, c.since)
    bn = _bottleneck(pstats)
    open_lots = [x for x in c.lots if x.stage != SHIPPED]
    mats = r.material_status()
    incoming = {k: v["incoming"] for k, v in mats.items()}

    materials = []
    for name, m in cfg.raw["materials"].items():
        st = mats.get(name, {"stock": 0, "incoming": []})
        materials.append({"name": name, "products": [p for p, v in cfg.raw["products"].items() if v["material"] == name],
                          "stock": st["stock"], "reorder_point": m["reorder_point"], "order_qty": m["order_qty"],
                          "incoming": [{"due": c.t(t), "qty": q} for t, q in st["incoming"]]})

    stages: list[dict] = [
        {"key": "materials", "label": "자재", "count": len(materials), "unit": "종", "run": 0, "wait": 0,
         "incoming": sum(len(m["incoming"]) for m in materials),
         "below": [m["name"] for m in materials if m["stock"] < m["reorder_point"]]},
        {"key": "orders", "label": "주문 접수", "count": sum(o["created_ts"] >= c.today for o in c.orders), "unit": "건",
         "run": 0, "wait": 0, "open": sum(o["shipped_ts"] is None for o in c.orders)},
    ]
    mw = [x for x in open_lots if x.stage == MATERIAL]
    next_in = min((incoming[x.material][0][0] for x in mw if incoming.get(x.material)), default=None)
    stages.append({"key": MATERIAL, "label": "자재 대기", "count": len(mw), "unit": "LOT", "run": 0, "wait": len(mw),
                   "next_receipt": c.t(next_in), "blocked": sum(x.blocked(c.now, c.blocked_h) for x in mw)})
    for p in cfg.processes:
        at = [x for x in open_lots if x.stage == p]
        run = sum(x.running for x in at)
        down = [d for d in (c.down(m.id) for m in cfg.machines if m.process == p) if d]
        stages.append({"key": p, "label": p, "process": True, "count": len(at), "unit": "LOT", "run": run,
                       "wait": len(at) - run, "down": down, "bottleneck": p == bn,
                       "blocked": sum(x.blocked(c.now, c.blocked_h) for x in at)})
    sw = [x for x in open_lots if x.stage == SHIP]
    stages.append({"key": SHIP, "label": "출하 대기", "count": len(sw), "unit": "LOT", "run": 0, "wait": len(sw)})
    shipped = [o for o in c.orders if o["shipped_ts"] is not None and o["shipped_ts"] >= c.today]
    stages.append({"key": SHIPPED, "label": "출하", "count": len(shipped), "unit": "건", "run": 0, "wait": 0,
                   "late": sum(o["shipped_ts"] > o["due_ts"] for o in shipped)})

    attention = []
    for x in sorted((x for x in open_lots if x.blocked(c.now, c.blocked_h)), key=lambda x: -x.wait_hours(c.now)):
        attention.append({"kind": "blocked", **c.lot_brief(x), "reason": c.reason(x, incoming)})
    risky = []
    for oid, o in c.order.items():
        risk, end, late = c.risk(oid)
        if risk:
            risky.append({"kind": "risk", "order_id": oid, "product": o["product"], "qty": o["qty"],
                          "due": c.t(o["due_ts"]), "end": c.t(end), "late_hours": late,
                          "wait": _wait(c.ofc[oid].wait)})
    attention += sorted(risky, key=lambda a: -a["late_hours"])

    open_orders = {x.order_id for x in open_lots}
    return {
        "now": c.t(c.now), "blocked_wait_hours": c.blocked_h, "stats_days": _settings(cfg)[1],
        "summary": {"orders": len(open_orders), "lots": len(open_lots), "qty": sum(x.qty for x in open_lots),
                    **lead_stats(c.lots, c.orders, c.since), "risk": len(risky),
                    "blocked": sum(1 for a in attention if a["kind"] == "blocked")},
        "stages": stages, "attention": attention, "materials": materials,
        "purchases": [{"po_id": p["po_id"], "material": p["material"], "qty": p["qty"], "ordered": c.t(p["ordered_ts"]),
                       "due": c.t(p["due_ts"]), "received": c.t(p["received_ts"])} for p in r.purchases(6)],
    }


@router.get("/stage/{process}")
def stage(process: str, request: Request, r=Depends(get_repo), mes=Depends(get_mes), cfg=Depends(get_cfg)):
    if process not in cfg.processes:
        raise HTTPException(404, f"공정 {process}이(가) 없습니다")
    c = _Ctx(request, r, mes, cfg)
    pstats = process_stats(c.lots, c.since)
    others = [s["avg_wait_hours"] for p, s in pstats.items() if p != process and s["avg_wait_hours"] is not None]
    at = [x for x in c.lots if x.stage == process]
    waiting = sorted((x for x in at if not x.running), key=lambda x: (x.step.planned_start, x.lot_id))
    running = [x for x in at if x.running]
    done = sorted(((s, x) for x in c.lots for s in x.steps
                   if s.process == process and s.done is not None and s.done >= c.today), key=lambda p: p[0].done,
                  reverse=True)
    setup = r.setup_minutes([s.wo_id for s, _ in done])
    machines = []
    for m in cfg.machines:
        if m.process != process:
            continue
        row = c.machines.get(m.id) or {}
        machines.append({"machine": m.id, "state": row.get("state"), "since": c.t(row.get("ts")),
                         "cause": row.get("cause"), "down": c.down(m.id)})
    st = pstats.get(process, {"avg_wait_hours": None, "avg_run_hours": None, "n": 0})
    return {
        "now": c.t(c.now), "process": process, "seq": cfg.processes.index(process) + 1,
        "bottleneck": _bottleneck(pstats) == process, "blocked_wait_hours": c.blocked_h, "stats_days": _settings(cfg)[1],
        "machines": machines,
        "stats": {**st, "others_avg_wait_hours": round(sum(others) / len(others), 2) if others else None},
        "waiting": [c.lot_brief(x) for x in waiting],
        "running": [{**c.lot_brief(x), "start": c.t(x.step.start), "produced": x.step.produced,
                     "forecast_end": c.ts(c.fc.wo[x.step.wo_id].end) if x.step.wo_id in c.fc.wo else None}
                    for x in running],
        "done_today": [{"lot_id": x.lot_id, "order_id": x.order_id, "product": x.product, "qty": s.qty,
                        "machine": s.machine, "start": c.t(s.start), "done": c.t(s.done),
                        "hours": round((s.done - s.start).total_seconds() / 3600, 2) if s.start else None,
                        "setup_min": round(setup[s.wo_id], 1) if s.wo_id in setup else None,
                        "good": s.good, "bad": s.bad} for s, x in done],
    }


@router.get("/orders/{order_id}")
def order(order_id: str, request: Request, r=Depends(get_repo), mes=Depends(get_mes), cfg=Depends(get_cfg)):
    c = _Ctx(request, r, mes, cfg)     # 앞에 기다리는 LOT 수는 모든 주문을 놓고 센다
    if order_id not in c.order:        # 오래전에 출하한 주문
        c = _Ctx(request, r, mes, cfg, order_id=order_id)
    o = c.order.get(order_id)
    if o is None:
        raise HTTPException(404, f"주문 {order_id}이(가) 없습니다")
    risk, end, late = c.risk(order_id)
    f = c.ofc.get(order_id)
    incoming = c.incoming()
    lots = []
    for x in (x for x in c.lots if x.order_id == order_id):
        steps = []
        for s in x.steps:
            fw = c.fc.wo.get(s.wo_id) if s.done is None else None
            steps.append({"seq": s.seq, "process": s.process, "machine": s.machine, "qty": s.qty,
                          "planned_start": c.t(s.planned_start), "planned_end": c.t(s.planned_end),
                          "ready": c.t(s.ready), "start": c.t(s.start), "done": c.t(s.done),
                          "produced": s.produced, "good": s.good, "bad": s.bad,
                          "forecast_start": c.ts(fw.start) if fw else None, "forecast_end": c.ts(fw.end) if fw else None,
                          "blocked": (x.step is s and x.blocked(c.now, c.blocked_h))})
        brief = c.lot_brief(x)
        if x.stage not in (SHIP, SHIPPED) and not x.running:
            brief["reason"] = c.reason(x, incoming)
        lots.append({**brief, "material": x.material, "material_lot": x.material_lot, "issued": c.t(x.issued),
                     "created": c.t(x.created), "steps": steps})
    return {
        "now": c.t(c.now), "blocked_wait_hours": c.blocked_h, "processes": cfg.processes,
        "order": {"order_id": order_id, "customer": o["customer"], "product": o["product"], "qty": o["qty"],
                  "due": c.t(o["due_ts"]), "created": c.t(o["created_ts"]), "source": o["source"],
                  "allocated": o["allocated"], "shipped": c.t(o["shipped_ts"])},
        "forecast_end": c.t(end) if end else (c.t(f.end) if f and f.end and o["shipped_ts"] is None else None),
        "risk": risk, "late_hours": late if risk else None, "wait": _wait(f.wait) if f else None,
        "lots": lots,
    }
