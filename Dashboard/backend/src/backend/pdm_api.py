"""설비 상세 화면용 API(4일차): 이상 점수, RUL, 고장 근거, 알람 이력, MTBF·MTTR, 계획 보전 명령."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from . import oee as oee_calc
from .mes_api import _local, _tz, get_cfg, get_repo

router = APIRouter(prefix="/api")

CAUSE_TEXT = {"bearing": "베어링", "cooling": "냉각 장치", "random": "돌발"}
LEVEL_TEXT = {0: "정상", 1: "주의", 2: "경고"}


def get_pdm(request: Request):
    return getattr(request.app.state, "pdm", None)


def _sensor(cfg, machine_id: str, metric: str | None) -> tuple[str, str]:
    m = cfg.machine(machine_id)
    p = (m.sensors.get(metric) if m and metric else None) or {}
    return p.get("label", metric or ""), p.get("unit", "")


def reason_text(cfg, r: dict) -> str | None:
    """근거 문장: 어느 센서가 이 제품 평소 값보다 얼마나 높은지, 주의 기준, 최근 변화."""
    if not r.get("top_metric") or r.get("top_resid") is None:
        return None
    label, unit = _sensor(cfg, r["machine_id"], r["top_metric"])
    s = (f"{label}이(가) 제품 {r['product']} 평소 값보다 {r['top_resid']:+.2f}{unit} "
         f"(주의 기준 +{r['top_thr']:.2f}{unit})")
    if r.get("slope6") is not None:
        s += f", 최근 가공 6시간 동안 {r['slope6']:+.2f}{unit} 변함"
    return s


def rul_text(r: dict) -> str | None:
    if r.get("rul_run_h") is None:
        return None
    return (f"{CAUSE_TEXT.get(r['cause'], r['cause'])} 고장까지 가공 약 {r['rul_run_h']:.0f}시간"
            f" (공장 시간 약 {r['rul_cal_h']:.0f}시간)")


class PdmNow(BaseModel):
    machine_id: str
    ts: datetime | None
    level: int
    level_text: str
    score: float | None
    cause: str | None
    rul_run_h: float | None
    rul_cal_h: float | None
    rul_text: str | None
    reason: str | None
    baseline_alarm: bool | None
    ratios: dict[str, float]


class PdmStatus(BaseModel):
    enabled: bool
    model: dict
    warn_hours: float | None
    machines: list[PdmNow]


def _now_out(cfg, r: dict | None, machine_id: str, tz) -> PdmNow:
    if r is None:
        return PdmNow(machine_id=machine_id, ts=None, level=0, level_text="자료 없음", score=None, cause=None,
                      rul_run_h=None, rul_cal_h=None, rul_text=None, reason=None, baseline_alarm=None, ratios={})
    return PdmNow(machine_id=machine_id, ts=_local(r["ts"], tz), level=r["level"], level_text=LEVEL_TEXT[r["level"]],
                  score=r["score"], cause=r["cause"], rul_run_h=r["rul_run_h"], rul_cal_h=r["rul_cal_h"],
                  rul_text=rul_text(r), reason=reason_text(cfg, r), baseline_alarm=r["baseline_alarm"],
                  ratios=r["ratios"] or {})


@router.get("/pdm", response_model=PdmStatus)
def pdm_status(request: Request, r=Depends(get_repo), cfg=Depends(get_cfg), pdm=Depends(get_pdm)):
    """설비별 최근 예지보전 점수(가공 1시간 단위)."""
    tz = _tz(request)
    enabled = bool(pdm and pdm.enabled)
    latest = {x["machine_id"]: x for x in r.pdm_latest()} if enabled else {}
    machines = [_now_out(cfg, latest.get(m.id), m.id, tz) for m in cfg.machines if m.id in latest or enabled]
    warn = pdm.model.cfg["rul"]["warn_hours"] if enabled else None
    return PdmStatus(enabled=enabled, model=pdm.meta if enabled else {}, warn_hours=warn, machines=machines)


class ScorePoint(BaseModel):
    ts: datetime
    score: float
    level: int
    rul_run_h: float | None
    rul_cal_h: float | None
    baseline_alarm: bool
    ratios: dict[str, float]


@router.get("/machines/{machine_id}/pdm", response_model=list[ScorePoint])
def pdm_history(machine_id: str, request: Request, hours: float = Query(24 * 7, gt=0, le=24 * 400),
                r=Depends(get_repo), cfg=Depends(get_cfg)):
    if cfg.machine(machine_id) is None:
        raise HTTPException(404, f"설비 없음: {machine_id}")
    clock = r.clock()
    if clock is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    tz = _tz(request)
    return [ScorePoint(ts=_local(x["ts"], tz), score=x["score"], level=x["level"], rul_run_h=x["rul_run_h"],
                       rul_cal_h=x["rul_cal_h"], baseline_alarm=x["baseline_alarm"], ratios=x["ratios"] or {})
            for x in r.pdm_scores(machine_id, clock[0] - timedelta(hours=hours))]


class AlarmOut(BaseModel):
    ts: datetime
    kind: str          # pdm_caution | pdm_warning | breakdown | repaired | maintenance | maintained
    text: str


@router.get("/machines/{machine_id}/alarms", response_model=list[AlarmOut])
def alarms(machine_id: str, request: Request, days: float = Query(30, gt=0, le=400),
           limit: int = Query(100, ge=1, le=1000), r=Depends(get_repo), cfg=Depends(get_cfg)):
    """알람 이력: 예지보전 경보(주의·경고로 올라간 때)와 고장·수리·계획 보전 기록. 최근 것부터."""
    if cfg.machine(machine_id) is None:
        raise HTTPException(404, f"설비 없음: {machine_id}")
    clock = r.clock()
    if clock is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    tz = _tz(request)
    since = clock[0] - timedelta(days=days)
    out = []
    for a in r.pdm_alarm_rises(machine_id, since):
        a = {**a, "machine_id": machine_id, "slope6": None}
        if a["level"] == 2:
            out.append(AlarmOut(ts=_local(a["ts"], tz), kind="pdm_warning", text=f"경고(보전 권고): {rul_text(a)}"))
        else:
            out.append(AlarmOut(ts=_local(a["ts"], tz), kind="pdm_caution", text=f"주의: {reason_text(cfg, a)}"))
    for e in r.machine_fault_events(machine_id, since):
        d = e["data"]
        what = CAUSE_TEXT.get(d.get("cause") or d.get("kind"), "")
        text = {"breakdown": f"고장 정지({what})",
                "repaired": f"수리 완료({what}, {d.get('repair_min', 0) / 60:.1f}시간)",
                "maintenance": f"계획 보전 시작({what})",
                "maintained": f"계획 보전 완료({what}, {d.get('maint_min', 0) / 60:.1f}시간)"}[e["event_type"]]
        out.append(AlarmOut(ts=_local(e["ts"], tz), kind=e["event_type"], text=text))
    out.sort(key=lambda a: a.ts, reverse=True)
    return out[:limit]


class Reliability(BaseModel):
    window_start: datetime
    window_end: datetime
    run_h: float
    failures: int
    mtbf_h: float | None
    repair_h: float
    mttr_h: float | None
    by_cause: dict[str, int]
    maintenance: int


@router.get("/machines/{machine_id}/reliability", response_model=Reliability)
def reliability(machine_id: str, request: Request, days: float = Query(30, gt=0, le=400),
                r=Depends(get_repo), cfg=Depends(get_cfg)):
    """MTBF = 총 가공 시간 / 고장 횟수, MTTR = 총 수리 시간 / 고장 횟수(명세 6절). 공구 교체·계획 보전은 고장이 아니다."""
    if cfg.machine(machine_id) is None:
        raise HTTPException(404, f"설비 없음: {machine_id}")
    clock = r.clock()
    if clock is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    t1 = clock[0]
    t0 = max(t1 - timedelta(days=days), cfg.start_time)
    before, changes = r.machine_state_changes(machine_id, t0, t1)
    mins = oee_calc.state_minutes([(c["ts"], c["state"]) for c in changes], before, t0, t1)
    events = r.machine_fault_events(machine_id, t0)
    fails = [e for e in events if e["event_type"] == "breakdown"]
    repair_min = sum(e["data"].get("repair_min", 0) for e in events if e["event_type"] == "repaired")
    by_cause: dict[str, int] = {}
    for e in fails:
        by_cause[e["data"]["cause"]] = by_cause.get(e["data"]["cause"], 0) + 1
    run_h = mins.get("RUN", 0.0) / 60
    n = len(fails)
    tz = _tz(request)
    return Reliability(window_start=t0.astimezone(tz), window_end=t1.astimezone(tz), run_h=round(run_h, 1),
                       failures=n, mtbf_h=round(run_h / n, 1) if n else None, repair_h=round(repair_min / 60, 1),
                       mttr_h=round(repair_min / 60 / n, 2) if n else None, by_cause=by_cause,
                       maintenance=sum(e["event_type"] == "maintenance" for e in events))


class MaintenanceRequest(BaseModel):
    kind: str          # bearing | cooling


@router.post("/machines/{machine_id}/maintenance", status_code=202)
def maintenance(machine_id: str, req: MaintenanceRequest, request: Request, cfg=Depends(get_cfg)):
    """계획 보전: 지금 깎는 제품 하나를 마친 뒤 베어링 교체(밀링, 2시간) 또는 냉각 장치 정비(연마, 1시간)."""
    m = cfg.machine(machine_id)
    if m is None:
        raise HTTPException(404, f"설비 없음: {machine_id}")
    faults = cfg.raw.get("faults") or {}
    allowed = [k for k in ("bearing", "cooling") if m.process in faults.get(k, {}).get("processes", [])]
    if req.kind not in allowed:
        raise HTTPException(400, f"{machine_id}({m.process})에 할 수 없는 보전: {req.kind}"
                                 + (f" (가능: {', '.join(allowed)})" if allowed else " (이 설비는 계획 보전 대상이 없음)"))
    cmd_id = uuid.uuid4().hex[:12]
    try:
        request.app.state.commander.send_fault({"cmd_id": cmd_id, "machine": machine_id, "kind": f"maintain_{req.kind}"})
    except (ConnectionError, RuntimeError, ValueError) as e:
        raise HTTPException(503, f"시뮬레이터에 명령을 보내지 못했습니다: {e}") from e
    return {"cmd_id": cmd_id}
