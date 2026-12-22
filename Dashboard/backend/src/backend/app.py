"""REST API. 화면과 분리되어 있어서 나중에 로그인·LLM 질의를 붙이기 쉽다."""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel

from simulator import config as factory_config
from simulator import errlog

from .erp_api import router as erp_router
from .mes_api import machine_status_list
from .mes_api import router as mes_router
from .pdm_api import router as pdm_router
from .schedule_api import router as schedule_router
from .flow_api import router as flow_router
from .twin_api import router as twin_router
from .errlog_api import router as errlog_router
from .warehouse_api import router as warehouse_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
CFG = factory_config.load()
errlog.install("backend", CFG)
TZ = ZoneInfo(CFG.raw.get("timezone", "Asia/Seoul"))


class SensorInfo(BaseModel):
    metric: str
    label: str
    unit: str


class MachineInfo(BaseModel):
    id: str
    process: str
    sensors: list[SensorInfo]


class Point(BaseModel):
    ts: datetime
    value: float


class ShiftInfo(BaseModel):
    name: str
    start: str  # "08:00"
    hours: float


class SimSettings(BaseModel):
    speed_options: list[float]
    handover_min: int
    shifts: list[ShiftInfo]
    lot_defect_alert: float     # LOT 불량률이 이 값을 넘으면 빨간색(설정 screen 절)
    list_rows: int              # 긴 표에서 처음 보이는 줄 수
    heartbeat_s: float          # 화면이 보이는 동안 "보고 있음" 신호를 보내는 간격(현실 초, 설정 viewer 절)
    idle_pause_s: float         # 신호가 이 초(현실) 동안 없으면 공장 시간을 멈춘다


class SpeedRequest(BaseModel):
    speed: float


class PauseRequest(BaseModel):
    paused: bool


class Clock(BaseModel):
    factory_ts: datetime
    speed: float
    updated_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.cfg = CFG
    if not hasattr(app.state, "repo"):
        from .repo import PgRepo
        app.state.repo = PgRepo(os.environ["DATABASE_URL"], last_seq=len(CFG.processes))
    if not hasattr(app.state, "commander"):
        from simulator.mqtt_io import (fault_cmd_topic, snapshot_cmd_topic, snapshot_topic, speed_cmd_topic,
                                       workorder_ack_topic, workorder_cmd_topic)

        from .commands import MqttCommander
        app.state.commander = MqttCommander(os.environ.get("MQTT_HOST", "localhost"),
                                            int(os.environ.get("MQTT_PORT", "1883")), speed_cmd_topic(CFG),
                                            lambda m: workorder_cmd_topic(CFG, m), fault_cmd_topic(CFG),
                                            snapshot_cmd_topic(CFG), snapshot_topic(CFG), workorder_ack_topic(CFG))
    from .service import MesService, start_loop
    app.state.mes = MesService(CFG, app.state.repo, app.state.commander)
    stop = threading.Event()
    threads: list[threading.Thread] = []
    from . import pdm_service
    own_pdm = not hasattr(app.state, "pdm")
    if own_pdm:
        app.state.pdm = pdm_service.PdmService(CFG, app.state.repo, os.environ.get("MODEL_DIR", "/models"))
    if (CFG.raw.get("scheduling") or {}).get("auto_maintenance", False):
        # 5일차(결정 0023): 예지보전 경고 -> 계획 보전 명령. 보전이 시작되면 MES가 재스케줄한다
        import uuid
        cmdr = app.state.commander
        app.state.pdm.on_warning = lambda m, cause: cmdr.send_fault(
            {"cmd_id": uuid.uuid4().hex[:12], "machine": m, "kind": f"maintain_{cause}"})
    from . import viewer
    app.state.viewer = viewer.ViewerWatch(VIEWER_IDLE_S)
    if getattr(app.state, "start_mes_loop", True):
        # 화면을 보고 있을 때만 공장 시간이 흐른다(결정 0034): 신호가 끊기면 멈춤 명령
        cmdr2 = app.state.commander
        threads.append(viewer.start_loop(app.state.viewer, app.state.repo.clock, lambda: cmdr2.set_paused(True), stop))
        # MES·ERP: 1초(현실)마다 공장 시각을 보고 주문·입고·출하·자재·발주·하달을 처리한다
        threads.append(start_loop(app.state.mes, app.state.repo.clock, stop))
        # 예지보전: 2초(현실)마다 새 센서 값으로 가공 1시간 단위 점수를 낸다(4일차)
        threads.append(pdm_service.start_loop(app.state.pdm, app.state.repo.clock, stop))
    yield
    stop.set()
    for t in threads:   # 처리 중인 주기가 끝난 뒤 DB 연결을 닫는다(끄는 도중 "pool closed" 오류 방지)
        t.join(timeout=30)
    del app.state.mes
    if own_pdm:
        del app.state.pdm
    for dep in (app.state.repo, app.state.commander):
        close = getattr(dep, "close", None)
        if close:
            close()


VIEWER_HEARTBEAT_S = float((CFG.raw.get("viewer") or {}).get("heartbeat_s", 30))
VIEWER_IDLE_S = float((CFG.raw.get("viewer") or {}).get("idle_pause_s", 300))

app = FastAPI(title="SmartFactory Dashboard API", lifespan=lifespan)
app.include_router(mes_router)
app.include_router(erp_router)
app.include_router(pdm_router)
app.include_router(schedule_router)
app.include_router(flow_router)
app.include_router(twin_router)
app.include_router(warehouse_router)
app.include_router(errlog_router)


def repo(request: Request):
    return request.app.state.repo


def commander(request: Request):
    return request.app.state.commander


@app.get("/api/health")
def health(r=Depends(repo)):
    return {"status": "ok", "db": r.ping()}


@app.get("/api/machines", response_model=list[MachineInfo])
def machines():
    return [
        MachineInfo(id=m.id, process=m.process,
                    sensors=[SensorInfo(metric=k, label=v["label"], unit=v["unit"]) for k, v in m.sensors.items()])
        for m in CFG.machines
    ]


@app.get("/api/sim", response_model=SimSettings)
def sim_settings():
    return SimSettings(
        speed_options=CFG.speed_options,
        handover_min=CFG.handover_min,
        shifts=[ShiftInfo(name=s.name, start=f"{s.start_min // 60:02d}:{s.start_min % 60:02d}", hours=s.minutes / 60)
                for s in CFG.shifts],
        lot_defect_alert=float((CFG.raw.get("screen") or {}).get("lot_defect_alert", 0.05)),
        list_rows=int((CFG.raw.get("screen") or {}).get("list_rows", 10)),
        heartbeat_s=VIEWER_HEARTBEAT_S,
        idle_pause_s=VIEWER_IDLE_S,
    )


@app.post("/api/sim/speed", status_code=202)
def set_speed(req: SpeedRequest, c=Depends(commander)):
    """배속 변경 요청. 시뮬레이터가 받아 적용하면 /api/clock의 speed가 바뀐다."""
    if req.speed not in CFG.speed_options:
        allowed = ", ".join(f"{o:g}" for o in CFG.speed_options)
        raise HTTPException(400, f"허용되지 않는 배속 {req.speed:g} (가능: {allowed})")
    try:
        c.set_speed(req.speed)
    except (ConnectionError, RuntimeError, ValueError) as e:
        raise HTTPException(503, f"시뮬레이터에 명령을 보내지 못했습니다: {e}") from e
    return {"requested_speed": req.speed}


@app.post("/api/sim/pause", status_code=202)
def set_paused(req: PauseRequest, c=Depends(commander)):
    """공장 시간 멈춤·다시 흐름 요청. 멈춘 동안 /api/clock의 speed는 0이고 공장 시각은 그대로다."""
    try:
        c.set_paused(req.paused)
    except (ConnectionError, RuntimeError, ValueError) as e:
        raise HTTPException(503, f"시뮬레이터에 명령을 보내지 못했습니다: {e}") from e
    return {"requested_paused": req.paused}


@app.post("/api/viewer/heartbeat", status_code=204)
def viewer_heartbeat():
    """화면이 보이는 동안 보내는 "보고 있음" 신호. 끊긴 지 idle_pause_s가 지나면 공장 시간을 멈춘다(결정 0034)."""
    app.state.viewer.seen()


@app.get("/api/clock", response_model=Clock)
def clock(r=Depends(repo)):
    row = r.clock()
    if row is None:
        raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
    return Clock(factory_ts=row[0].astimezone(TZ), speed=row[1], updated_at=row[2])


@app.get("/api/machines/{machine_id}/sensors", response_model=list[Point])
def sensors(machine_id: str, metric: str, since: datetime | None = None,
            limit: int = Query(500, ge=1, le=5000), r=Depends(repo)):
    m = CFG.machine(machine_id)
    if m is None:
        raise HTTPException(404, f"설비 없음: {machine_id}")
    if metric not in m.sensors:
        raise HTTPException(404, f"{machine_id}에 센서 없음: {metric}")
    return [Point(ts=ts.astimezone(TZ), value=v) for ts, v in r.sensors(machine_id, metric, since, limit)]


def live_payload(r) -> dict:
    """화면 머리말과 설비 상태 지도에 1초마다 밀어 주는 내용."""
    row = r.clock()
    clock = Clock(factory_ts=row[0].astimezone(TZ), speed=row[1], updated_at=row[2]) if row else None
    return jsonable_encoder({"clock": clock, "machines": machine_status_list(r, CFG, TZ)})


@app.websocket("/api/ws/live")
async def live(ws: WebSocket):
    """실시간 전송(결정 0001: 메인 화면부터 폴링 대신 WebSocket). 1초(현실)마다 공장 시각과 설비 상태를 보낸다."""
    await ws.accept()
    try:
        while True:
            await ws.send_json(await run_in_threadpool(live_payload, ws.app.state.repo))
            await asyncio.sleep(1)
    except (WebSocketDisconnect, RuntimeError):
        pass
