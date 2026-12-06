"""스케줄 화면용 API(5일차): 설비별 간트 차트(계획과 실제), 고장·계획 보전 구간, 재스케줄 전후 비교, 다시 계획 요청."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from .mes_api import _local, _tz, get_cfg, get_repo

router = APIRouter(prefix="/api")
DOWN_STATES = ("BREAKDOWN", "MAINT")


class Bar(BaseModel):
    wo_id: str
    lot_id: str
    order_id: str
    seq: int
    machine_id: str
    product: str
    qty: int
    planned_start: datetime
    planned_end: datetime
    actual_start: datetime | None
    actual_end: datetime | None
    due_ts: datetime
    status: str            # done(끝남) | running(가공 중) | queued(설비에 보냄, 시작 전) | held(MES가 쥐고 있음, 다시 계획 가능)


class Down(BaseModel):
    machine_id: str
    state: str             # BREAKDOWN | MAINT
    start: datetime
    end: datetime | None   # None = 아직 멈춰 있음


class RunItem(BaseModel):
    wo_id: str
    machine_id: str
    lot_id: str
    product: str
    start: datetime
    end: datetime
    setup: bool


class Run(BaseModel):
    run_id: int
    ts: datetime
    trigger: str
    method: str
    status: str
    n_ops: int
    tardy_min: float
    setup_min: float
    items: list[RunItem]


class Gantt(BaseModel):
    now: datetime
    method: str
    window_start: datetime
    window_end: datetime
    machines: list[str]
    bars: list[Bar]
    downs: list[Down]
    runs: list[Run]        # 최근 재스케줄(최근 것부터). 전후 비교는 [1] -> [0]


def _status(r: dict) -> str:
    if r["done_ts"]:
        return "done"
    if r["started_ts"]:
        return "running"
    return "queued" if r["dispatched_ts"] else "held"


@router.get("/schedule", response_model=Gantt)
def gantt(request: Request, hours_back: float = Query(24, ge=0, le=24 * 30), hours_ahead: float | None = Query(None, gt=0, le=24 * 30),
          runs: int = Query(2, ge=0, le=20), r=Depends(get_repo), cfg=Depends(get_cfg)):
    clock = r.clock()
    if clock is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    now = clock[0]
    sched = cfg.raw.get("scheduling") or {}
    ahead = hours_ahead if hours_ahead is not None else float(sched.get("horizon_hours", 72))
    t0, t1 = now - timedelta(hours=hours_back), now + timedelta(hours=ahead)
    tz = _tz(request)
    bars = []
    for x in r.gantt_wos(t0):
        if x["done_ts"] and x["done_ts"] < t0:
            continue
        if x["planned_start"] > t1 and not x["started_ts"]:
            continue
        bars.append(Bar(wo_id=x["wo_id"], lot_id=x["lot_id"], order_id=x["order_id"], seq=x["seq"],
                        machine_id=x["machine_id"], product=x["product"], qty=x["qty"],
                        planned_start=_local(x["planned_start"], tz), planned_end=_local(x["planned_end"], tz),
                        actual_start=_local(x["started_ts"], tz) if x["started_ts"] else None,
                        actual_end=_local(x["done_ts"], tz) if x["done_ts"] else None,
                        due_ts=_local(x["due_ts"], tz), status=_status(x)))
    downs = []
    machines = [m.id for m in cfg.machines]
    for m in machines:
        before, changes = r.machine_state_changes(m, t0, now)
        seq = ([(t0, before)] if before else []) + [(c["ts"], c["state"]) for c in changes]
        for (ts, st), nxt in zip(seq, seq[1:] + [(None, None)]):
            if st in DOWN_STATES:
                downs.append(Down(machine_id=m, state=st, start=_local(max(ts, t0), tz),
                                  end=_local(nxt[0], tz) if nxt[0] else None))
    out_runs = []
    for x in r.schedule_runs(runs):
        out_runs.append(Run(run_id=x["run_id"], ts=_local(x["ts"], tz), trigger=x["trigger"], method=x["method"],
                            status=x["status"], n_ops=x["n_ops"], tardy_min=x["tardy_min"], setup_min=x["setup_min"],
                            items=[RunItem(wo_id=i[0], machine_id=i[1], lot_id=i[2], product=i[3],
                                           start=datetime.fromisoformat(i[4]).astimezone(tz),
                                           end=datetime.fromisoformat(i[5]).astimezone(tz), setup=i[6])
                                   for i in x["items"]]))
    return Gantt(now=_local(now, tz), method=sched.get("method", "fifo"), window_start=_local(t0, tz),
                 window_end=_local(t1, tz), machines=machines, bars=bars, downs=downs, runs=out_runs)


@router.post("/schedule/run", status_code=202)
def run_now(request: Request):
    """사용자 요청 재스케줄: 다음 MES 주기(현실 1초 안)에 다시 계획한다."""
    mes = getattr(request.app.state, "mes", None)
    if mes is None or not getattr(mes, "hold", False):
        raise HTTPException(409, "재스케줄은 scheduling.method가 edd 또는 cpsat일 때만 합니다")
    mes.request_reschedule("user")
    return {"queued": True}
