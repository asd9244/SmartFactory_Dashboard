"""ERP·메인 화면·제어 API: 주문과 납기 예측, 자재·완제품 재고, 원가, 메인 화면 지표, 고장·주문 넣기."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from simulator.config import FactoryConfig

from . import erp
from .mes_api import _local, _tz, get_cfg, get_repo
from .predict import Wait

router = APIRouter(prefix="/api")

WAIT_TEXT = {"breakdown": "{} 고장 수리 대기", "maintenance": "{} 계획 보전 대기", "queue": "{} 대기열", "material": "{} 입고 대기"}


def get_mes(request: Request):
    return request.app.state.mes


def _now(r) -> datetime:
    clock = r.clock()
    if clock is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    return clock[0]


class WaitOut(BaseModel):
    kind: str          # breakdown | queue | material
    where: str         # 설비 ID 또는 자재 이름
    hours: float
    text: str


def _wait(w: Wait | None) -> WaitOut | None:
    if w is None:
        return None
    return WaitOut(kind=w.kind, where=w.where, hours=round(w.minutes / 60, 2), text=WAIT_TEXT[w.kind].format(w.where))


class OrderOut(BaseModel):
    order_id: str
    customer: str
    product: str
    qty: int
    due_ts: datetime
    created_ts: datetime
    source: str
    allocated: int           # 여유 재고에서 끌어 쓴 수량
    make_qty: int            # LOT으로 만드는 수량(여유 수량·보충 포함)
    good: int
    inspected: int
    waiting_lots: int        # 자재 대기 LOT 수
    status: str              # WAIT_MATERIAL | IN_PROGRESS | SHIPPED
    shipped_ts: datetime | None
    predicted_end: datetime | None
    margin_hours: float | None   # 납기 - (출하 또는 예상 완료). 음수면 늦음
    late: bool | None
    wait: WaitOut | None


def _orders(r, mes, now: datetime, limit: int, tz) -> list[OrderOut]:
    fcs = mes.order_forecasts(now)
    out = []
    for o in r.orders(limit):
        fc = fcs.get(o["order_id"])
        end = o["shipped_ts"] or (fc.end if fc else None)
        margin = (o["due_ts"] - end).total_seconds() / 3600 if end else None
        status = ("SHIPPED" if o["shipped_ts"] else "WAIT_MATERIAL" if o["waiting_lots"] == o["lots"] and o["lots"]
                  else "IN_PROGRESS")
        out.append(OrderOut(
            **{k: o[k] for k in ("order_id", "customer", "product", "qty", "source", "allocated", "make_qty", "good",
                                 "inspected", "waiting_lots")},
            due_ts=_local(o["due_ts"], tz), created_ts=_local(o["created_ts"], tz), status=status,
            shipped_ts=_local(o["shipped_ts"], tz), predicted_end=_local(fc.end, tz) if fc and not o["shipped_ts"] else None,
            margin_hours=round(margin, 2) if margin is not None else None,
            late=margin < 0 if margin is not None else None,
            wait=_wait(fc.wait) if fc and not o["shipped_ts"] else None))
    return out


@router.get("/orders", response_model=list[OrderOut])
def orders(request: Request, limit: int = Query(200, ge=1, le=2000), r=Depends(get_repo), mes=Depends(get_mes)):
    """주문 목록과 납기 예측. 예상 완료 = 마지막 LOT 검사가 끝나는 시각."""
    return _orders(r, mes, _now(r), limit, _tz(request))


class NewOrder(BaseModel):
    customer: str = Field(min_length=1, max_length=40)
    product: str
    qty: int = Field(ge=1, le=500)
    due_days: float = Field(gt=0, le=14)


@router.post("/orders", status_code=201)
def add_order(req: NewOrder, r=Depends(get_repo), mes=Depends(get_mes), cfg=Depends(get_cfg)):
    """제어 화면에서 주문 추가. 지금 공장 시각에 들어온 주문으로 처리한다."""
    if req.product not in cfg.products:
        raise HTTPException(400, f"없는 제품: {req.product} (가능: {', '.join(cfg.products)})")
    oid = mes.add_order(_now(r), req.customer, req.product, req.qty, req.due_days)
    return {"order_id": oid}


class MaterialOut(BaseModel):
    material: str
    stock: int
    on_order: int
    waiting: int             # 자재를 기다리는 LOT의 필요 수량
    position: int            # 재고 위치 = 재고 + 입고 예정 - 자재 대기
    reorder_point: int
    order_qty: int
    lead_days: float
    unit_cost: float


class PurchaseOut(BaseModel):
    po_id: str
    material: str
    qty: int
    ordered_ts: datetime
    due_ts: datetime
    received_ts: datetime | None


class InventoryOut(BaseModel):
    product: str
    waiting_shipment: int    # 출하 전 주문에 모인 양품
    free: int                # 여유 재고(다음 주문에 먼저 쓴다)


class StockOut(BaseModel):
    materials: list[MaterialOut]
    purchases: list[PurchaseOut]
    finished: list[InventoryOut]


@router.get("/stock", response_model=StockOut)
def stock(request: Request, r=Depends(get_repo), cfg=Depends(get_cfg)):
    """자재(환봉) 재고와 발주, 완제품 재고."""
    tz = _tz(request)
    st = r.material_status()
    mats = []
    for name, m in cfg.raw["materials"].items():
        s = st.get(name, {"stock": 0, "on_order": 0, "waiting": 0})
        mats.append(MaterialOut(material=name, stock=s["stock"], on_order=s["on_order"], waiting=s["waiting"],
                                position=s["stock"] + s["on_order"] - s["waiting"], reorder_point=m["reorder_point"],
                                order_qty=m["order_qty"], lead_days=m["lead_days"], unit_cost=m["unit_cost"]))
    goods = r.order_goods()
    free = erp.free_stock(goods)
    held: dict[str, int] = {}
    for o in goods:
        if not o.shipped:
            held[o.product] = held.get(o.product, 0) + max(0, min(o.good, o.qty - o.allocated))
    return StockOut(
        materials=mats,
        purchases=[PurchaseOut(**{**p, "ordered_ts": _local(p["ordered_ts"], tz), "due_ts": _local(p["due_ts"], tz),
                                  "received_ts": _local(p["received_ts"], tz)}) for p in r.purchases(30)],
        finished=[InventoryOut(product=p, waiting_shipment=held.get(p, 0), free=max(0, free.get(p, 0)))
                  for p in cfg.products])


class CostOut(BaseModel):
    product: str
    lots: int
    started: int             # 투입 수량(LOT 수량 합)
    good: int
    material: float          # 투입 1개당 재료비
    processing: float        # 투입 1개당 가공비(가공 + 셋업)
    defect_loss: float       # 불량품 비용을 양품에 나눠 얹은 몫
    unit_cost: float | None  # 양품 1개당 원가 = 재료비 + 가공비 + 불량 손실


def cost_rows(rows: list[dict], cfg: FactoryConfig) -> list[CostOut]:
    """LOT별 시간·수량으로 제품별 단위당 원가를 계산한다."""
    hourly = cfg.raw["cost"]["machine_hourly"]
    proc = {m.id: m.process for m in cfg.machines}
    agg: dict[str, dict] = {}
    for row in rows:
        a = agg.setdefault(row["product"], {"lots": 0, "started": 0, "good": 0, "material": 0.0, "processing": 0.0})
        a["lots"] += 1
        a["started"] += row["qty"]
        a["good"] += row["good"]
        a["material"] += row["qty"] * cfg.raw["materials"][row["material"]]["unit_cost"]
        for kind in ("run_min", "setup_min"):
            for m, minutes in row[kind].items():
                a["processing"] += minutes / 60 * hourly[proc[m]]
    out = []
    for p in cfg.products:
        a = agg.get(p)
        if not a:
            continue
        total = a["material"] + a["processing"]
        unit = total / a["good"] if a["good"] else None
        out.append(CostOut(product=p, lots=a["lots"], started=a["started"], good=a["good"],
                           material=round(a["material"] / a["started"], 1),
                           processing=round(a["processing"] / a["started"], 1),
                           defect_loss=round(unit - total / a["started"], 1) if unit else 0.0,
                           unit_cost=round(unit, 1) if unit else None))
    return out


@router.get("/costs", response_model=list[CostOut])
def costs(days: float = Query(7, gt=0, le=365), r=Depends(get_repo), cfg=Depends(get_cfg)):
    """최근 days일(공장 시간) 동안 검사를 모두 마친 LOT으로 계산한 제품별 단위당 원가."""
    t1 = _now(r)
    return cost_rows(r.lot_costs(max(t1 - timedelta(days=days), cfg.start_time - timedelta(days=1)), t1), cfg)


class MachineLive(BaseModel):
    id: str
    process: str
    state: str | None
    cause: str | None
    since: datetime | None
    wo_id: str | None
    queue: int               # 끝나지 않은 작업지시 수
    backlog_hours: float     # 남은 작업 시간 = 대기열의 가공·셋업 시간 + 남은 수리 시간
    repair_until: datetime | None


class SummaryOut(BaseModel):
    window_start: datetime
    window_end: datetime
    planned: int
    good: int
    inspected: int
    achievement: float | None    # 달성률 = 양품 / 계획 수량
    defect_rate: float | None
    shipped: int
    on_time: int
    on_time_rate: float | None   # 납기 준수율 = 납기 안에 출하한 주문 / 출하한 주문
    bottleneck: str | None       # 남은 작업 시간이 가장 긴 설비(결정 0018)
    machines: list[MachineLive]
    late_orders: list[OrderOut]


@router.get("/summary", response_model=SummaryOut)
def summary(request: Request, hours: float = Query(24, gt=0, le=24 * 31), r=Depends(get_repo),
            mes=Depends(get_mes), cfg=Depends(get_cfg)):
    """메인 화면: 최근 hours시간의 달성률·불량률·납기 준수율, 설비 상태 지도, 병목, 지연 예상 주문."""
    tz = _tz(request)
    t1 = _now(r)
    t0 = max(t1 - timedelta(hours=hours), cfg.start_time)
    k = r.kpi_counts(t0, t1, len(cfg.processes))
    fc = mes.forecast_now(t1)
    states = {s["machine_id"]: s for s in r.machine_states()}
    open_wos = r.open_work_orders()
    machines = []
    for m in cfg.machines:
        s = states.get(m.id, {})
        rep = fc.repair_until.get(m.id)
        machines.append(MachineLive(
            id=m.id, process=m.process, state=s.get("state"), cause=s.get("cause"), since=_local(s.get("ts"), tz),
            wo_id=s.get("wo_id"), queue=open_wos.get(m.id, 0),
            backlog_hours=round(fc.machine_work.get(m.id, 0.0) / 60, 2),
            repair_until=_local(cfg.factory_time(rep), tz) if rep is not None else None))
    busiest = max(machines, key=lambda x: x.backlog_hours)
    late = [o for o in _orders(r, mes, t1, 300, tz) if o.status != "SHIPPED" and o.late]
    return SummaryOut(
        window_start=t0.astimezone(tz), window_end=t1.astimezone(tz), planned=k["planned"], good=k["good"],
        inspected=k["inspected"], achievement=k["good"] / k["planned"] if k["planned"] else None,
        defect_rate=(k["inspected"] - k["good"]) / k["inspected"] if k["inspected"] else None,
        shipped=k["shipped"], on_time=k["on_time"],
        on_time_rate=k["on_time"] / k["shipped"] if k["shipped"] else None,
        bottleneck=busiest.id if busiest.backlog_hours > 0 else None, machines=machines,
        late_orders=sorted(late, key=lambda o: o.margin_hours or 0))


class FaultRequest(BaseModel):
    machine: str
    kind: str                # breakdown | bearing | cooling


FAULT_TEXT = {"breakdown": "돌발 고장", "bearing": "베어링 마모", "cooling": "냉각 이상"}


@router.post("/control/fault", status_code=202)
def inject_fault(req: FaultRequest, request: Request, cfg=Depends(get_cfg)):
    """제어 화면: 돌발 고장 발생, 베어링 마모 빠르게 시작(밀링), 냉각 이상 시작(연마)."""
    m = cfg.machine(req.machine)
    if m is None:
        raise HTTPException(404, f"설비 없음: {req.machine}")
    faults = cfg.raw.get("faults") or {}
    allowed = {"breakdown"} | {k for k in ("bearing", "cooling") if m.process in faults.get(k, {}).get("processes", [])}
    if req.kind not in allowed:
        names = ", ".join(FAULT_TEXT[k] for k in sorted(allowed))
        raise HTTPException(400, f"{req.machine}({m.process})에 넣을 수 없는 고장: {req.kind} (가능: {names})")
    cmd_id = uuid.uuid4().hex[:12]
    try:
        request.app.state.commander.send_fault({"cmd_id": cmd_id, "machine": req.machine, "kind": req.kind})
    except (ConnectionError, RuntimeError, ValueError) as e:
        raise HTTPException(503, f"시뮬레이터에 명령을 보내지 못했습니다: {e}") from e
    return {"cmd_id": cmd_id}
