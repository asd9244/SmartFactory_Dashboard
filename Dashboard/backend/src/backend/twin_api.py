"""디지털 트윈 실험 API(6일차, 결정 0025). 실험은 한 번에 하나, 뒤에서 돌리고 결과는 메모리에만 둔다(저장 안 함).

순서: 시뮬레이터에 상태 요약 요청 -> 수집기가 그 시각까지 DB에 다 쓸 때까지 기다림 -> DB 표 읽기
-> 현재 조건, 바꾼 조건을 차례로 미래 N일 돌림(같은 시드).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import twin

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/twin")


class RunRequest(BaseModel):
    condition: str
    days: float


class Jobs:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.current: dict | None = None

    def busy(self) -> bool:
        return self.current is not None and self.current["status"] not in ("done", "error")

    def update(self, **kw) -> None:
        with self.lock:
            self.current.update(kw)


def _jobs(request: Request) -> Jobs:
    st = request.app.state
    if not hasattr(st, "twin_jobs"):
        st.twin_jobs = Jobs()
    return st.twin_jobs


def capture(cfg, repo, commander, pdm, settings: dict) -> twin.TwinState:
    """지금 공장 상태를 모은다. 시뮬레이터 요약의 시각(cut)까지 DB를 맞춘다."""
    body = commander.request_snapshot(float(settings.get("snapshot_timeout_s", 90)), float(settings.get("snapshot_retry_s", 5)))
    snap = body["snapshot"]
    cut = cfg.factory_time(float(snap["t"]))
    deadline = time.monotonic() + float(settings.get("catchup_timeout_s", 20))
    while True:
        clk = repo.clock()
        paused = clk is not None and clk[1] == 0
        # 수집기는 토픽마다 따로 쓴다: 공장 시각이 2분 더 지나야 cut까지의 이벤트가 다 들어왔다고 본다(멈춤이면 잠깐 기다림)
        if clk is not None and clk[0] >= cut + (timedelta(0) if paused else timedelta(minutes=2)):
            if paused:
                time.sleep(1.0)
            break
        if time.monotonic() > deadline:
            raise TimeoutError("수집기가 상태 요약 시각까지 DB에 쓰지 못함")
        time.sleep(0.2)
    rows = repo.twin_rows(cut)
    run_since = twin.run_minutes_since(cfg, rows["replaced"], repo.state_changes_since, cut)
    warm = pdm.export_state() if pdm is not None and getattr(pdm, "enabled", False) else None
    return twin.TwinState(snap=snap, rows=rows, run_since=run_since, pdm=warm,
                          model=getattr(pdm, "model", None))


def _work(app_state, jobs: Jobs, cond: str, days: float) -> None:
    cfg = app_state.cfg
    try:
        jobs.update(status="snapshot")
        st = capture(cfg, app_state.repo, app_state.commander, getattr(app_state, "pdm", None), twin.twin_settings(cfg))
        jobs.update(status="running", snapshot_ts=cfg.factory_time(float(st.snap["t"])).isoformat())
        base = twin.run_condition(cfg, st, None, days, lambda p: jobs.update(progress=0.5 * p))
        var = twin.run_condition(cfg, st, cond, days, lambda p: jobs.update(progress=0.5 + 0.5 * p))
        # 재생 자료(배치도)는 크므로 결과와 따로 둔다: 진행 상황을 자주 묻는 /latest에는 싣지 않는다
        rep = {"baseline": base.pop("replay"), "variant": var.pop("replay")}
        jobs.update(status="done", progress=1.0, baseline=base, variant=var, replay=rep,
                    finished_at=datetime.now(timezone.utc).isoformat())
    except Exception as e:   # noqa: BLE001 - 화면에 원인을 보여 준다
        log.exception("디지털 트윈 실험 실패")
        jobs.update(status="error", error=f"{type(e).__name__}: {e}")


@router.get("/options")
def options(request: Request):
    cfg = request.app.state.cfg
    pdm = getattr(request.app.state, "pdm", None)
    has_model = pdm is not None and getattr(pdm, "enabled", False)
    s = twin.twin_settings(cfg)
    return {"days_options": s.get("days_options", [1, 3, 7]),
            "conditions": [{"id": k, **twin.describe(cfg, k, has_model)} for k in twin.CONDITIONS],
            "baseline": twin.describe(cfg, None, has_model)}


@router.post("/runs", status_code=202)
def start_run(req: RunRequest, request: Request):
    cfg = request.app.state.cfg
    if req.condition not in twin.CONDITIONS:
        raise HTTPException(422, f"모르는 조건: {req.condition}")
    if req.days not in twin.twin_settings(cfg).get("days_options", [1, 3, 7]):
        raise HTTPException(422, f"고를 수 없는 기간: {req.days:g}일")
    jobs = _jobs(request)
    with jobs.lock:
        if jobs.busy():
            raise HTTPException(409, "다른 실험이 돌고 있습니다")
        jid = uuid.uuid4().hex[:8]
        jobs.current = {"id": jid, "condition": req.condition, "days": req.days, "status": "queued",
                        "progress": 0.0, "started_at": datetime.now(timezone.utc).isoformat(),
                        "snapshot_ts": None, "baseline": None, "variant": None, "error": None}
    threading.Thread(target=_work, args=(request.app.state, jobs, req.condition, req.days),
                     name="twin", daemon=True).start()
    return {"id": jid}


@router.get("/runs/latest")
def latest(request: Request):
    jobs = _jobs(request)
    with jobs.lock:
        return {k: v for k, v in jobs.current.items() if k != "replay"} if jobs.current else None


@router.get("/runs/latest/replay")
def latest_replay(request: Request):
    """가장 최근 실험의 재생 자료(2D 배치도): 설비 상태 변화, LOT 이동 경로, 누적 양품. 두 조건 모두."""
    jobs = _jobs(request)
    with jobs.lock:
        cur = jobs.current
        if not cur or cur.get("status") != "done" or not cur.get("replay"):
            raise HTTPException(404, "끝난 실험이 없습니다")
        return {"id": cur["id"], **cur["replay"]}
