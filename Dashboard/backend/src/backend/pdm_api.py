"""설비 상세 화면용 API(4일차): 이상 점수, RUL, 고장 근거, 알람 이력, MTBF·MTTR, 계획 보전 명령."""
from __future__ import annotations

import math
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


# ---- 센서 경보 기준(센서 화면 설명) ----
class ProductLimit(BaseModel):
    product: str
    usual: float | None          # 평소 값(새 공구, 충분히 데워진 상태)
    caution: float | None        # 주의 기준 = 평소 값 + 모델의 주의 폭
    usual_worn: float | None     # 공구 교체 직전의 평소 값(공구 마모가 영향을 주는 센서만)
    low: float | None = None     # 검사 외경: 합격 범위
    high: float | None = None


class SensorLimit(BaseModel):
    metric: str
    label: str
    unit: str
    products: list[ProductLimit]
    margin: float | None         # 주의 폭(평소 값보다 이만큼 높으면 기준 넘음). 제품 공통
    hours: int | None            # 1시간 평균이 기준을 이 시간(가공) 연속 넘으면 주의
    raw_limit: float | None      # 비교 기준(제품 구분 없는 고정 상한)
    signs: list[str]             # 이 센서에 나타나는 고장·이상 조짐


def _signs(cfg, process: str, metric: str, unit: str) -> list[str]:
    raw, f = cfg.raw, cfg.raw.get("faults") or {}
    out = []
    tool = raw.get("tool") or {}
    if process in tool.get("processes", []) and metric in tool.get("sensor_gain", {}):
        g = tool["sensor_gain"][metric]
        at = g * tool["replace_every"] / tool["life_mean"]
        out.append(f"공구 마모: 공구가 닳을수록 조금씩 오릅니다. 교체 직전(마모 {tool['replace_every']})에는 약 +{at:.2f}{unit}, "
                   f"수명 한계에서는 +{g:g}{unit}. 한계를 넘긴 공구는 불량 확률이 {tool['over_limit']['defect_rate'] * 100:g}%p 늘어납니다. "
                   f"공구 마모는 평소 값에 포함되어 있어 주의를 내지 않습니다(정해진 개수마다 교체).")
    b = f.get("bearing") or {}
    if process in b.get("processes", []) and metric in b.get("sensor_gain", {}):
        g, k = b["sensor_gain"][metric], b["curve"]
        part = lambda p: g * (math.exp(k * p) - 1) / (math.exp(k) - 1)  # noqa: E731  시뮬레이터와 같은 곡선
        out.append(f"베어링 마모(고장 원인): 수명이 다가올수록 점점 빠르게 커집니다. 평소보다 수명 50%에서 +{part(0.5):.2f}{unit}, "
                   f"80%에서 +{part(0.8):.2f}{unit}, 고장 직전 +{g:g}{unit}. 주의 기준을 넘는 때가 조짐입니다.")
    c = f.get("cooling") or {}
    if process in c.get("processes", []) and metric == "coolant_temp":
        lo, hi = c["rise_hours"]
        out.append(f"냉각 이상(고장 원인): 시작되면 가공 {lo:g}~{hi:g}시간에 걸쳐 서서히 올라 평소보다 +{c['temp_rise']:g}{unit}에 이르면 "
                   f"설비가 멈춥니다. +{c['temp_rise'] * c['defect_from']:g}{unit}를 넘으면 불량 확률이 {c['defect_rate'] * 100:g}%p 늘어납니다.")
    if metric == "diameter":
        tol = (raw.get("inspection") or {}).get("tolerance_mm")
        out.append(f"제품마다 정해진 외경에서 ±{tol:g}{unit}를 벗어나면 불합격입니다. 공구 한계 초과·냉각 이상 때 불합격이 늘어납니다.")
    if not out:
        out.append("이 센서와 이어진 고장 원인은 없습니다. 제품과 가동 이력(얼마나 오래 돌아 데워졌나)에 따라 오르내립니다.")
    return out


@router.get("/machines/{machine_id}/sensor-limits", response_model=list[SensorLimit])
def sensor_limits(machine_id: str, cfg=Depends(get_cfg), pdm=Depends(get_pdm)):
    """센서별 경보 기준: 제품별 평소 값과 주의 기준(지금 쓰는 예지보전 모델 값), 고장 원인별 조짐 설명."""
    m = cfg.machine(machine_id)
    if m is None:
        raise HTTPException(404, f"설비 없음: {machine_id}")
    model = pdm.model if (pdm and pdm.enabled) else None
    tool = cfg.raw.get("tool") or {}
    out = []
    for metric, p in m.sensors.items():
        unit = p.get("unit", "")
        coef = model.coef.get(machine_id, {}).get(metric) if model else None
        margin = model.thr[machine_id][metric] if coef is not None else None
        worn = m.process in tool.get("processes", []) and metric in tool.get("sensor_gain", {})
        prods = []
        for prod, info in cfg.products.items():
            if metric == "diameter":
                tol = (cfg.raw.get("inspection") or {}).get("tolerance_mm", 0.0)
                d = float(info["diameter_mm"])
                prods.append(ProductLimit(product=prod, usual=d, caution=None, usual_worn=None, low=d - tol, high=d + tol))
                continue
            usual = model.usual(machine_id, metric, prod) if coef is not None else None
            n = tool["replace_every"] / tool["wear_per_piece"].get(prod, 1.0) if worn else None
            prods.append(ProductLimit(
                product=prod, usual=usual, caution=None if usual is None else usual + margin,
                usual_worn=model.usual(machine_id, metric, prod, n) if (worn and coef is not None) else None))
        hours = None
        if model is not None and coef is not None:
            consec = model.cfg["consecutive"]
            hours = int(consec.get(metric, consec.get("default", 3)))
        out.append(SensorLimit(
            metric=metric, label=p.get("label", metric), unit=unit, products=prods, margin=margin, hours=hours,
            raw_limit=model.raw_thr.get(machine_id, {}).get(metric) if model else None,
            signs=_signs(cfg, m.process, metric, unit)))
    return out
