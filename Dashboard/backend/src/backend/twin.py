"""디지털 트윈 실험(6일차, 결정 0025). 입출력 없음.

지금 공장 상태(시뮬레이터 요약 + DB의 ERP·MES 표)를 메모리 공장으로 옮기고, 조건 하나를 바꿔 미래 N일을
최대 속도로 돌린다. "현재 조건"과 "바꾼 조건"은 같은 시드로 돌려, 결과 차이가 조건에서만 나오게 한다.

- 상태 복사: 요약 저장 방식. 마모량·대기열·가공 중인 작업·고장 남은 시간은 시뮬레이터가 요약해 준다(실제 값).
  난수열은 복사하지 않는다(트윈은 자기 시드로 앞으로를 뽑는다)
- MES·ERP: 과거 데이터 생성과 같은 코드(service.py + MemRepo + history.advance)
- 보전 정책: 지금 공장과 같은 정책(예지보전 경고 -> 계획 보전)이 기본. 예지보전 모델은 실시간 점수 계산의 상태를
  복사해 이어 간다(정답 표는 쓰지 않는다)
"""
from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from simulator import config
from simulator.config import FactoryConfig
from simulator.core import Factory, MachineEvent

from .history import DirectCommander, TeeSink, advance
from .memrepo import MemRepo
from .mes import WorkOrderPlan
from .oee import compute as oee_compute
from .oee import state_minutes
from .policy import PredictivePolicy, PreventivePolicy
from .service import MesService

# 화면에서 고르는 조건(명세 6절: 연마기 +1대, 보전 정책 변경, 작업 순서 변경)
CONDITIONS = {
    "extra_grinder": "연마기 +1대",
    "policy_reactive": "보전 정책: 사후보전(고장 나면 수리)",
    "policy_preventive": "보전 정책: 예방보전(정해진 가공 시간마다 교체)",
    "order_edd": "작업 순서: 납기 빠른 순(EDD)",
}
POLICY_NAMES = {"predictive": "예지보전", "preventive": "예방보전", "reactive": "사후보전"}
SCHED_NAMES = {"cpsat": "OR-Tools 최적화", "edd": "납기 빠른 순(EDD)", "fifo": "만든 순서"}


@dataclass
class TwinState:
    """실험 시작점. snap: 시뮬레이터 요약, rows: PgRepo.twin_rows(cut)."""
    snap: dict
    rows: dict
    run_since: dict[str, dict[str, float]] = field(default_factory=dict)   # 설비 -> 부품 -> 교체 뒤 가공 분
    pdm: tuple | None = None        # (HourlyBuilder, {설비: MachineScorer}) 실시간 예지보전 상태 복사본
    model: Any = None               # 예지보전 모델(없으면 예지보전을 못 한다)


def twin_settings(cfg: FactoryConfig) -> dict:
    return cfg.raw.get("twin") or {}


def baseline_policy(cfg: FactoryConfig, has_model: bool) -> str:
    """지금 공장의 보전 정책. 예지보전 경고로 보전 명령을 내도록 켜져 있고 모델이 있으면 예지보전."""
    auto = (cfg.raw.get("scheduling") or {}).get("auto_maintenance", False)
    return "predictive" if auto and has_model else "reactive"


def condition_setup(cfg: FactoryConfig, cond: str | None, has_model: bool) -> tuple[FactoryConfig, str]:
    """조건 -> (실험용 설정, 보전 정책). cond=None이면 현재 조건."""
    raw = cfg.raw
    policy = baseline_policy(cfg, has_model)
    if cond is None:
        return cfg, policy
    if cond == "extra_grinder":
        extra = dict(twin_settings(cfg)["extra_machine"])
        if any(m["id"] == extra["id"] for m in raw["machines"]):
            raise ValueError(f"설비 ID 중복: {extra['id']}")
        return config.parse({**raw, "machines": raw["machines"] + [extra]}), policy
    if cond == "policy_reactive":
        return cfg, "reactive"
    if cond == "policy_preventive":
        return cfg, "preventive"
    if cond == "order_edd":
        return config.parse({**raw, "scheduling": {**(raw.get("scheduling") or {}), "method": "edd"}}), policy
    raise ValueError(f"모르는 조건: {cond}")


def describe(cfg: FactoryConfig, cond: str | None, has_model: bool) -> dict:
    c, policy = condition_setup(cfg, cond, has_model)
    return {"label": "현재 조건" if cond is None else CONDITIONS[cond],
            "machines": len(c.machines), "policy": POLICY_NAMES[policy],
            "scheduling": SCHED_NAMES.get((c.raw.get("scheduling") or {}).get("method", "fifo"), "")}


# ---- 상태 싣기 ----
def _later(ts: datetime | None, cut: datetime) -> datetime | None:
    """cut 뒤의 일은 아직 일어나지 않은 것으로 본다."""
    return None if ts is None or ts > cut else ts


def load_repo(cfg: FactoryConfig, st: TwinState) -> MemRepo:
    """DB 표(cut까지)와 시뮬레이터 요약으로 MemRepo를 채운다.

    하달: 시뮬레이터가 받은 작업지시(대기열·가공 중)와 끝난 작업지시만 하달된 것으로 본다. DB에는 하달로 적혔지만
    시뮬레이터에 아직 닿지 않은 것은 하달 전으로 돌려, 트윈의 MES가 다시 보낸다(어느 쪽에도 없는 작업이 생기지 않게).
    """
    cut = cfg.factory_time(float(st.snap["t"]))
    r = st.rows
    repo = MemRepo(cfg)
    for o in r["orders"]:
        repo.orders[o["order_id"]] = {k: o[k] for k in ("order_id", "customer", "product", "qty", "due_ts",
                                                       "created_ts", "source", "allocated")}
        repo.orders[o["order_id"]]["shipped_ts"] = _later(o["shipped_ts"], cut)
    for p in r["purchases"]:
        repo.purchases[p["po_id"]] = {**{k: p[k] for k in ("po_id", "material", "qty", "ordered_ts", "due_ts")},
                                      "received_ts": _later(p["received_ts"], cut)}
    for lt in r["lots"]:
        issued = _later(lt["issued_ts"], cut)
        repo.lots[lt["lot_id"]] = {**{k: lt[k] for k in ("lot_id", "order_id", "product", "qty", "created_ts",
                                                         "kind", "material")},
                                   "material_lot": lt["material_lot"] if issued else None, "issued_ts": issued}
        repo.lots_by_order.setdefault(lt["order_id"], []).append(lt["lot_id"])
    prog = {p["wo_id"]: {"produced": int(p["produced"]), "started": bool(p["started"]), "done_ts": p["done_ts"]}
            for p in r["wo_prog"]}
    repo.wo_prog = prog
    in_sim = {w["wo_id"] for m in st.snap["machines"].values()
              for w in m["queue"] + ([m["current"]] if m.get("current") else [])}
    for w in r["wos"]:
        done = (prog.get(w["wo_id"]) or {}).get("done_ts") is not None
        disp = (w["dispatched_ts"] or cut) if (done or w["wo_id"] in in_sim) else None
        plan = WorkOrderPlan(w["wo_id"], w["lot_id"], w["seq"], w["process"], w["machine_id"], w["product"],
                             w["qty"], w["planned_start"], w["planned_end"], w["created_ts"])
        repo.wos[w["wo_id"]] = {"plan": plan, "wo_id": w["wo_id"], "lot_id": w["lot_id"], "seq": w["seq"],
                                "machine_id": w["machine_id"], "product": w["product"], "qty": w["qty"],
                                "created_ts": w["created_ts"], "dispatched_ts": disp}
        if not done:
            repo._open_wos.add(w["wo_id"])
    repo.lot_insp = {x["lot_id"]: [int(x["n"]), int(x["good"]), x["last_ts"]] for x in r["lot_insp"]}
    for x in r["pass_ts"]:
        repo.order_pass_ts.setdefault(x["order_id"], []).append(x["ts"])
    repo.machine_state = {x["machine_id"]: (x["ts"], x["state"], x["cause"]) for x in r["states"]}
    repo.machine_product = {x["machine_id"]: x["product"] for x in r["products"] if x["product"]}
    return repo


# ---- 보전 정책 ----
def make_policy(cfg: FactoryConfig, name: str, st: TwinState):
    if name == "preventive":
        pv = (cfg.raw.get("maintenance_policy") or {}).get("preventive") or {}
        pol = PreventivePolicy(cfg, pv.get("bearing_hours"), pv.get("cooling_hours"))
        # 교체 뒤 이미 가공한 시간을 이어 센다(정비 기록에서 셈, 현장에서도 아는 값)
        for cause, machines in pol.targets.items():
            for m in machines:
                pol.last[(m, cause)] = -st.run_since.get(m, {}).get(cause, 0.0)
        return pol
    if name == "predictive":
        if st.model is None:
            return None
        pol = PredictivePolicy(cfg, st.model)
        if st.pdm:
            builder, scorers = copy.deepcopy(st.pdm, {id(st.model): st.model})
            for mid, mm in pol.builder.m.items():      # 실험으로 늘린 설비는 새로 센다
                builder.m.setdefault(mid, mm)
            builder.on_row = pol._row
            pol.builder = builder
            pol.scorers = {**pol.scorers, **scorers}
        return pol
    return None


# ---- 결과 ----
class Collect:
    def __init__(self) -> None:
        self.events: list[MachineEvent] = []

    def sensor(self, r) -> None:
        pass

    def truth(self, t) -> None:
        pass

    def event(self, e: MachineEvent) -> None:
        self.events.append(e)


def metrics(cfg: FactoryConfig, repo: MemRepo, events: list[MachineEvent], t0: float, t1: float) -> dict:
    """실험 기간 [t0, t1]의 결과.

    - 양품 수(처리량): 최종 검사에서 합격한 제품 수
    - 납기 준수율: 기간 안에 출하한 주문 중 납기 안에 출하한 비율(메인 화면과 같은 정의, repo.kpi_counts)
    - OEE: 검사 설비를 뺀 설비의 평균(명세 6절 정의, oee.py)
    """
    c0, c1 = cfg.factory_time(t0), cfg.factory_time(t1)
    last = cfg.processes[-1]
    proc = {m.id: m.process for m in cfg.machines}
    changes: dict[str, list] = defaultdict(list)
    std, produced = defaultdict(float), defaultdict(int)
    made_by: dict[tuple, str] = {}
    insp: dict[tuple, bool] = {}
    counts = defaultdict(int)
    down = defaultdict(float)
    for e in events:
        if e.type == "state":
            changes[e.machine].append((cfg.factory_time(e.t), e.data["state"]))
        elif e.type == "part_done":
            produced[e.machine] += 1
            std[e.machine] += cfg.std_time(e.data["product"], proc[e.machine])
            key = (e.data["lot_id"], e.data["piece"])
            if "pass" in e.data:
                insp[key] = bool(e.data["pass"])
            else:
                made_by.setdefault(key, set()).add(e.machine)
        elif e.type == "repaired":
            counts["breakdowns"] += 1
            down["breakdown_h"] += e.data["repair_min"] / 60
        elif e.type == "maintained":
            counts["maintenances"] += 1
            down["maint_h"] += e.data["maint_min"] / 60
    inspected, good = defaultdict(int), defaultdict(int)
    for key, ok in insp.items():
        for m in made_by.get(key, ()):
            inspected[m] += 1
            good[m] += ok
    oee = {}
    for m, ch in changes.items():
        if proc.get(m) == last:
            continue
        o = oee_compute(state_minutes(ch, None, c0, c1), std[m], produced[m], inspected[m], good[m])
        oee[m] = o.oee
    vals = [v for v in oee.values() if v is not None]
    shipped = [o for o in repo.orders.values() if o["shipped_ts"] is not None and c0 < o["shipped_ts"] <= c1]
    on_time = sum(1 for o in shipped if o["shipped_ts"] <= o["due_ts"])
    return {
        "good": sum(insp.values()), "inspected": len(insp), "shipped_orders": len(shipped),
        "on_time": on_time, "on_time_rate": on_time / len(shipped) if shipped else None,
        "oee_avg": sum(vals) / len(vals) if vals else None,
        "oee_by_machine": {m: oee[m] for m in sorted(oee)},
        "breakdowns": counts["breakdowns"], "maintenances": counts["maintenances"],
        "breakdown_h": round(down["breakdown_h"], 2), "maint_h": round(down["maint_h"], 2),
    }


# ---- 재생(2D 배치도, 결정 0027) ----
# LOT 위치: M = 자재 대기, Q:<공정> = 그 공정 앞에서 대기, R:<설비> = 그 설비에서 가공, S = 출하 대기, X = 출하
def lot_positions(repo: MemRepo) -> dict[str, str]:
    """실험 시작 때 LOT마다 어디에 있는지. 이미 출하한 주문의 LOT은 뺀다."""
    steps: dict[str, list[dict]] = defaultdict(list)
    for w in repo.wos.values():
        steps[w["lot_id"]].append(w)
    out = {}
    for lot_id, lt in repo.lots.items():
        o = repo.orders.get(lt["order_id"])
        if o is not None and o["shipped_ts"] is not None:
            continue
        if lt["issued_ts"] is None or not steps[lot_id]:
            out[lot_id] = "M"
            continue
        out[lot_id] = "S"
        for w in sorted(steps[lot_id], key=lambda x: x["seq"]):
            prog = repo.wo_prog.get(w["wo_id"]) or {}
            if prog.get("done_ts") is None:
                out[lot_id] = f"R:{w['machine_id']}" if prog.get("started") else f"Q:{w['plan'].process}"
                break
    return out


def replay(cfg: FactoryConfig, repo: MemRepo, start_pos: dict[str, str], start_state: dict[str, str],
           events: list[MachineEvent], t0: float, t1: float, bin_min: float) -> dict:
    """실험 기간을 화면에서 다시 보도록: 설비 상태 변화, LOT 이동 경로, 누적 양품(bin_min분 단위). 시각은 t0부터 분."""
    c0 = cfg.factory_time(t0)
    rel = lambda dt: round((dt - c0).total_seconds() / 60, 2)   # noqa: E731
    machines = [{"id": m.id, "process": m.process} for m in cfg.machines]
    last_seq = {}
    first_proc = {}
    for w in repo.wos.values():
        last_seq[w["lot_id"]] = max(last_seq.get(w["lot_id"], 0), w["seq"])
        if w["seq"] == 1:
            first_proc[w["lot_id"]] = w["plan"].process
    seq_proc = {(w["lot_id"], w["seq"]): w["plan"].process for w in repo.wos.values()}
    # (시각, 같은 시각 안 순서, 위치). 순서: 생김 0 < 출고 1 < 공정 k 시작 2k < 끝 2k+1 < 출하 999
    path: dict[str, list[tuple]] = {k: [(0.0, -1, v)] for k, v in start_pos.items()}
    for lot_id, lt in repo.lots.items():
        if lot_id not in path and lt["created_ts"] > c0:
            path[lot_id] = [(rel(lt["created_ts"]), 0, "M")]
        if lot_id in path and lt["issued_ts"] is not None and lt["issued_ts"] > c0 and lot_id in first_proc:
            path[lot_id].append((rel(lt["issued_ts"]), 1, f"Q:{first_proc[lot_id]}"))
    states: dict[str, list] = {m["id"]: [[0.0, start_state.get(m["id"], "IDLE")]] for m in machines}
    good, bins = [], int(round((t1 - t0) / bin_min))
    for e in events:
        t = round(e.t - t0, 2)
        d = e.data
        if e.type == "state":
            states.setdefault(e.machine, []).append([t, d["state"]])
        elif e.type in ("wo_start", "wo_done") and d["lot_id"] in path:
            k = int(d["seq"])
            if e.type == "wo_start":
                path[d["lot_id"]].append((t, 2 * k, f"R:{e.machine}"))
            else:
                nxt = seq_proc.get((d["lot_id"], k + 1))
                pos = f"Q:{nxt}" if nxt and k < last_seq.get(d["lot_id"], k) else "S"
                path[d["lot_id"]].append((t, 2 * k + 1, pos))
        elif e.type == "part_done" and d.get("pass"):
            good.append(t)
    for lot_id in path:
        o = repo.orders.get(repo.lots[lot_id]["order_id"])
        if o is not None and o["shipped_ts"] is not None and o["shipped_ts"] > c0:
            path[lot_id].append((rel(o["shipped_ts"]), 999, "X"))
    cum, i = [], 0
    for b in range(bins):
        while i < len(good) and good[i] <= (b + 1) * bin_min:
            i += 1
        cum.append(i)
    lots = []
    for lot_id, p in path.items():
        p.sort(key=lambda x: (x[0], x[1]))
        pts = []
        for t, _, pos in p:
            if pts and pts[-1][1] == pos:
                continue
            if pts and pts[-1][1] == "X":
                break   # 주문은 양품 수가 차면 출하한다: 남은 검사가 끝나기 전에 출하될 수 있다. 출하가 끝
            pts.append([t, pos])
        lt = repo.lots[lot_id]
        lots.append({"id": lot_id, "product": lt["product"], "order_id": lt["order_id"], "path": pts})
    lots.sort(key=lambda x: (x["path"][0][0], x["id"]))
    return {"start_ts": c0.isoformat(), "minutes": round(t1 - t0, 2), "bin_min": bin_min,
            "processes": list(cfg.processes), "machines": machines,
            "states": states, "lots": lots, "good_cum": cum}


def run_condition(cfg: FactoryConfig, st: TwinState, cond: str | None, days: float,
                  progress: Callable[[float], None] | None = None) -> dict:
    """조건 하나로 미래 days일을 돌려 결과를 낸다. progress(0~1)."""
    c, policy_name = condition_setup(cfg, cond, st.model is not None)
    tick = float(twin_settings(cfg).get("tick_min", 10))
    repo = load_repo(c, st)
    col = Collect()
    policy = make_policy(c, policy_name, st)
    sinks = [col] + ([policy] if policy else [])
    factory = Factory.from_snapshot(c, TeeSink(repo, sinks), st.snap, seed=c.seed)
    commander = DirectCommander(factory)
    mes = MesService(c, repo, commander)
    if mes.hold:
        mes.request_reschedule("twin")    # 실험 시작: 남은 작업을 이 조건으로 다시 계획한다
    t0 = factory.now
    end = t0 + days * 1440
    start_pos = lot_positions(repo)
    start_state = {m: s for m, (_, s, _) in repo.machine_state.items()}
    advance(c, factory, mes, commander, end, tick, policy,
            (lambda t: progress((t - t0) / (end - t0))) if progress else None)
    return {**metrics(c, repo, col.events, t0, end), "condition": describe(cfg, cond, st.model is not None),
            "replay": replay(c, repo, start_pos, start_state, col.events, t0, end, tick)}


def run_minutes_since(cfg: FactoryConfig, replaced: list[dict], changes_of: Callable, cut: datetime) -> dict:
    """설비·부품별 마지막 교체(없으면 첫 이벤트) 뒤 가공(RUN) 분. changes_of(설비, t0, t1) -> [(ts, state)]."""
    faults = cfg.raw.get("faults") or {}
    out: dict[str, dict[str, float]] = {}
    for r in replaced:
        for cause in ("bearing", "cooling"):
            procs = faults.get(cause, {}).get("processes", [])
            if not any(m.id == r["machine_id"] and m.process in procs for m in cfg.machines):
                continue
            since = r[cause] or r["first"]
            mins = state_minutes(changes_of(r["machine_id"], since, cut), None, since, cut)
            out.setdefault(r["machine_id"], {})[cause] = mins.get("RUN", 0.0)
    return out
