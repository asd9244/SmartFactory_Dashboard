"""MES 화면용 API: 작업지시, LOT과 LOT 추적, 설비 상태, OEE."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from simulator.config import FactoryConfig

from . import oee as oee_calc

router = APIRouter(prefix="/api")


def get_repo(request: Request):
    return request.app.state.repo


def get_cfg(request: Request) -> FactoryConfig:
    return request.app.state.cfg


def _tz(request: Request) -> ZoneInfo:
    return ZoneInfo(request.app.state.cfg.raw.get("timezone", "Asia/Seoul"))


def _local(dt: datetime | None, tz: ZoneInfo) -> datetime | None:
    return dt.astimezone(tz) if dt else None


class WorkOrderOut(BaseModel):
    wo_id: str
    lot_id: str
    seq: int
    process: str
    machine_id: str
    product: str
    qty: int
    planned_start: datetime
    planned_end: datetime
    dispatched_ts: datetime | None
    actual_start: datetime | None
    actual_end: datetime | None
    produced: int
    failed: int
    progress: float          # 0~1
    status: str              # PLANNED(하달 전) | WAITING(하달됨, 시작 전) | RUNNING | DONE


class LotOut(BaseModel):
    lot_id: str
    order_id: str
    customer: str
    product: str
    qty: int
    material_lot: str
    created_ts: datetime
    due_ts: datetime
    steps_done: int
    steps_total: int
    current_process: str | None
    inspected: int
    good: int
    failed: int
    started: datetime | None
    finished: datetime | None
    status: str              # WAITING | RUNNING | DONE


class FailedPiece(BaseModel):
    ts: datetime
    piece: int
    diameter: float


class LotTrace(BaseModel):
    lot: LotOut
    work_orders: list[WorkOrderOut]   # 공정 순서. 어느 설비를 언제 거쳤는지
    failed_pieces: list[FailedPiece]


class MachineStatus(BaseModel):
    id: str
    process: str
    state: str | None
    cause: str | None = None     # 고장 원인 (state가 BREAKDOWN일 때)
    since: datetime | None
    wo_id: str | None
    open_work_orders: int


class OeeOut(BaseModel):
    machine_id: str
    process: str
    window_start: datetime
    window_end: datetime
    planned_min: float
    run_min: float
    availability: float | None
    performance: float | None
    quality: float | None
    oee: float | None
    idle_share: float | None
    minutes: dict[str, float]
    produced: int
    inspected: int
    good: int


def _wo_out(r: dict, tz: ZoneInfo) -> WorkOrderOut:
    status = ("DONE" if r["actual_end"] else "RUNNING" if r["actual_start"]
              else "WAITING" if r["dispatched_ts"] else "PLANNED")
    return WorkOrderOut(
        **{k: r[k] for k in ("wo_id", "lot_id", "seq", "process", "machine_id", "product", "qty", "produced", "failed")},
        planned_start=_local(r["planned_start"], tz), planned_end=_local(r["planned_end"], tz),
        dispatched_ts=_local(r["dispatched_ts"], tz), actual_start=_local(r["actual_start"], tz),
        actual_end=_local(r["actual_end"], tz), progress=min(1.0, r["produced"] / r["qty"]), status=status)


def _lot_out(r: dict, cfg: FactoryConfig, tz: ZoneInfo) -> LotOut:
    total = len(cfg.processes)
    done = r["steps_done"]
    status = "DONE" if r["finished"] else "RUNNING" if r["started"] else "WAITING"
    return LotOut(
        **{k: r[k] for k in ("lot_id", "order_id", "customer", "product", "qty", "material_lot", "inspected", "failed")},
        created_ts=_local(r["created_ts"], tz), due_ts=_local(r["due_ts"], tz), steps_done=done, steps_total=total,
        current_process=cfg.processes[done] if done < total else None, good=r["inspected"] - r["failed"],
        started=_local(r["started"], tz), finished=_local(r["finished"], tz), status=status)


@router.get("/work-orders", response_model=list[WorkOrderOut])
def work_orders(request: Request, machine_id: str | None = None, lot_id: str | None = None,
                limit: int = Query(200, ge=1, le=2000), r=Depends(get_repo)):
    tz = _tz(request)
    return [_wo_out(row, tz) for row in r.work_orders(limit, machine_id=machine_id, lot_id=lot_id)]


@router.get("/lots", response_model=list[LotOut])
def lots(request: Request, limit: int = Query(100, ge=1, le=1000), r=Depends(get_repo), cfg=Depends(get_cfg)):
    tz = _tz(request)
    return [_lot_out(row, cfg, tz) for row in r.lots(limit)]


@router.get("/lots/{lot_id}", response_model=LotTrace)
def lot_trace(request: Request, lot_id: str, r=Depends(get_repo), cfg=Depends(get_cfg)):
    """LOT 추적: 환봉 LOT -> 제품 LOT -> 거친 설비와 시각 -> 검사 불합격 제품."""
    tz = _tz(request)
    rows = r.lots(1, lot_id=lot_id)
    if not rows:
        raise HTTPException(404, f"LOT 없음: {lot_id}")
    wos = sorted(r.work_orders(100, lot_id=lot_id), key=lambda w: w["seq"])
    return LotTrace(lot=_lot_out(rows[0], cfg, tz), work_orders=[_wo_out(w, tz) for w in wos],
                    failed_pieces=[FailedPiece(ts=_local(p["ts"], tz), piece=p["piece"], diameter=p["diameter"])
                                   for p in r.failed_pieces(lot_id)])


@router.get("/machines/status", response_model=list[MachineStatus])
def machine_status(request: Request, r=Depends(get_repo), cfg=Depends(get_cfg)):
    return machine_status_list(r, cfg, _tz(request))


def machine_status_list(r, cfg: FactoryConfig, tz: ZoneInfo) -> list[MachineStatus]:
    states = {s["machine_id"]: s for s in r.machine_states()}
    open_wos = r.open_work_orders()
    out = []
    for m in cfg.machines:
        s = states.get(m.id, {})
        out.append(MachineStatus(id=m.id, process=m.process, state=s.get("state"), cause=s.get("cause"),
                                 since=_local(s.get("ts"), tz),
                                 wo_id=s.get("wo_id"), open_work_orders=open_wos.get(m.id, 0)))
    return out


@router.get("/oee", response_model=list[OeeOut])
def oee(request: Request, hours: float = Query(24, gt=0, le=24 * 31), r=Depends(get_repo), cfg=Depends(get_cfg)):
    """설비별 OEE: 최근 hours시간(공장 시간). 공장 시작보다 앞은 자른다."""
    tz = _tz(request)
    clock = r.clock()
    if clock is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    t1 = clock[0]
    t0 = max(t1 - timedelta(hours=hours), cfg.start_time)
    before, changes = r.state_changes(t0, t1)
    produced: dict[str, float] = {}
    counts: dict[str, int] = {}
    proc_of = {m.id: m.process for m in cfg.machines}
    for row in r.produced(t0, t1):
        m = row["machine_id"]
        if m in proc_of:
            produced[m] = produced.get(m, 0.0) + row["n"] * cfg.std_time(row["product"], proc_of[m])
            counts[m] = counts.get(m, 0) + row["n"]
    inspect_machines = [m.id for m in cfg.machines if m.process == cfg.processes[-1]]
    qual = {q["machine_id"]: q for q in r.quality(t0, t1, inspect_machines)}
    out = []
    for m in cfg.machines:
        ch = [(c["ts"], c["state"]) for c in changes if c["machine_id"] == m.id]
        mins = oee_calc.state_minutes(ch, before.get(m.id), t0, t1)
        q = qual.get(m.id, {"inspected": 0, "good": 0})
        res = oee_calc.compute(mins, produced.get(m.id, 0.0), counts.get(m.id, 0), q["inspected"], q["good"])
        out.append(OeeOut(machine_id=m.id, process=m.process, window_start=t0.astimezone(tz),
                          window_end=t1.astimezone(tz), planned_min=res.planned_min, run_min=res.run_min,
                          availability=res.availability, performance=res.performance, quality=res.quality,
                          oee=res.oee, idle_share=res.idle_share, minutes=res.minutes, produced=res.produced,
                          inspected=res.inspected, good=res.good))
    return out
