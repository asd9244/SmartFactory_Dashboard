"""디지털 트윈 실험(twin.py, 결정 0025). DB 없이: 과거 데이터 생성으로 며칠 돌린 공장을 시작점으로 쓴다."""
from __future__ import annotations

import json

import pytest

from backend import twin
from backend.history import simulate
from simulator import config

CFG = config.load()
START_DAYS = 4


def rows_from(repo) -> dict:
    """MemRepo를 PgRepo.twin_rows와 같은 모양으로(시험용)."""
    return {
        "orders": [dict(o) for o in repo.orders.values()],
        "purchases": [dict(p) for p in repo.purchases.values()],
        "lots": [dict(lt) for lt in repo.lots.values()],
        "wos": [{"wo_id": w["wo_id"], "lot_id": w["lot_id"], "seq": w["seq"], "process": w["plan"].process,
                 "machine_id": w["machine_id"], "product": w["product"], "qty": w["qty"],
                 "planned_start": w["plan"].planned_start, "planned_end": w["plan"].planned_end,
                 "created_ts": w["created_ts"], "dispatched_ts": w["dispatched_ts"]} for w in repo.wos.values()],
        "wo_prog": [{"wo_id": k, **v} for k, v in repo.wo_prog.items()],
        "lot_insp": [{"lot_id": k, "n": v[0], "good": v[1], "last_ts": v[2]} for k, v in repo.lot_insp.items()],
        "pass_ts": [{"order_id": k, "ts": ts} for k, v in repo.order_pass_ts.items() for ts in v],
        "states": [{"machine_id": m, "ts": ts, "state": s, "cause": c} for m, (ts, s, c) in repo.machine_state.items()],
        "products": [{"machine_id": m, "product": p} for m, p in repo.machine_product.items()],
    }


@pytest.fixture(scope="module")
def start():
    cfg = config.parse({**CFG.raw, "scheduling": {**CFG.raw["scheduling"], "method": "edd"}})
    run = simulate(cfg, START_DAYS, tick_min=10)
    snap = json.loads(json.dumps(run.factory.snapshot(), allow_nan=False))   # MQTT로 오가는 것처럼
    return cfg, run, twin.TwinState(snap=snap, rows=rows_from(run.repo))


def test_load_repo_matches_live_state(start):
    cfg, run, st = start
    repo = twin.load_repo(cfg, st)
    assert repo.open_wos() == run.repo.open_wos()
    assert repo.order_goods() == run.repo.order_goods()
    assert repo.material_status() == run.repo.material_status()


def test_wo_dispatched_in_db_but_not_in_simulator_is_sent_again(start):
    cfg, run, st = start
    open_disp = [w for w in run.repo.open_wos() if w["dispatched"] and not w["started"]]
    assert open_disp
    wid = open_disp[0]["wo_id"]
    snap = json.loads(json.dumps(st.snap))
    for m in snap["machines"].values():
        m["queue"] = [w for w in m["queue"] if w["wo_id"] != wid]
    repo = twin.load_repo(cfg, twin.TwinState(snap=snap, rows=st.rows))
    assert repo.wos[wid]["dispatched_ts"] is None


def test_same_seed_same_result(start):
    cfg, _, st = start
    a = twin.run_condition(cfg, st, None, 1)
    b = twin.run_condition(cfg, st, None, 1)
    assert a == b
    assert a["good"] > 0 and a["oee_avg"] is not None


def test_run_does_not_change_start_state(start):
    cfg, _, st = start
    before = json.dumps(st.snap, sort_keys=True), json.dumps(st.rows, sort_keys=True, default=str)
    twin.run_condition(cfg, st, "extra_grinder", 1)
    assert (json.dumps(st.snap, sort_keys=True), json.dumps(st.rows, sort_keys=True, default=str)) == before


def test_extra_grinder_is_used(start):
    cfg, _, st = start
    r = twin.run_condition(cfg, st, "extra_grinder", 2)
    assert "G-02" in r["oee_by_machine"]
    assert r["condition"]["machines"] == len(cfg.machines) + 1


def test_conditions_describe_policy_and_order(start):
    cfg, _, _ = start
    assert twin.describe(cfg, "policy_preventive", True)["policy"] == "예방보전"
    assert twin.describe(cfg, "order_edd", True)["scheduling"] == "납기 빠른 순(EDD)"
    with pytest.raises(ValueError):
        twin.condition_setup(cfg, "nope", True)


def test_preventive_counts_run_time_since_last_replacement(start):
    cfg, _, st = start
    hours = CFG.raw["maintenance_policy"]["preventive"]["bearing_hours"]
    worn = twin.TwinState(snap=st.snap, rows=st.rows, run_since={"M-01": {"bearing": hours * 60}})
    pol = twin.make_policy(cfg, "preventive", worn)
    sent = []
    pol.on_tick(st.snap["t"], None, lambda m, k: sent.append((m, k)) or True)
    assert ("M-01", "maintain_bearing") in sent and ("M-02", "maintain_bearing") not in sent


def test_metrics_on_time_rate_same_as_main_screen(start):
    """메인 화면(repo.kpi_counts)과 같은 정의: 기간 안에 출하한 주문 중 납기 안에 출하한 비율."""
    cfg, run, _ = start
    t0, t1 = 1440, START_DAYS * 1440
    c0, c1 = cfg.factory_time(t0), cfg.factory_time(t1)
    shipped = [o for o in run.repo.orders.values() if o["shipped_ts"] and c0 < o["shipped_ts"] <= c1]
    on_time = sum(1 for o in shipped if o["shipped_ts"] <= o["due_ts"])
    m = twin.metrics(cfg, run.repo, [], t0, t1)
    assert shipped and m["shipped_orders"] == len(shipped) and m["on_time"] == on_time
    assert m["on_time_rate"] == on_time / len(shipped)


# ---- API ----
class _Repo:
    def __init__(self, cfg, st):
        self.cfg, self.st = cfg, st

    def clock(self):
        return (self.cfg.factory_time(self.st.snap["t"] + 5), 60.0, None)

    def twin_rows(self, cut):
        return {**self.st.rows, "replaced": []}

    def state_changes_since(self, m, t0, t1):
        return []

    def ping(self):
        return True


class _Commander:
    def __init__(self, snap):
        self.snap = snap

    def request_snapshot(self, timeout, retry_s=5.0):
        return {"req": "x", "snapshot": self.snap}


def test_snapshot_request_is_sent_again_until_answered():
    """시뮬레이터가 복원 중이라 앞의 요청을 못 받아도, 다시 보낸 요청에 답하면 받는다. 끝내 답이 없으면 TimeoutError."""
    import threading
    from types import SimpleNamespace

    from backend.commands import MqttCommander

    cmd = object.__new__(MqttCommander)
    cmd.snapshot_cmd_topic, cmd._waiting, sent = "t", {}, []

    def publish(topic, payload):
        sent.append(payload["req"])
        if len(sent) == 3:   # 세 번째 요청부터 시뮬레이터가 받는다
            body = {"req": payload["req"], "snapshot": {"t": 1}}
            threading.Timer(0.01, cmd._on_snapshot, (None, None, SimpleNamespace(payload=json.dumps(body)))).start()
    cmd._publish = publish
    assert cmd.request_snapshot(5, retry_s=0.05)["snapshot"] == {"t": 1}
    assert len(set(sent)) == 1 and len(sent) == 3
    sent.clear()
    cmd._publish = lambda topic, payload: sent.append(1)
    with pytest.raises(TimeoutError):
        cmd.request_snapshot(0.2, retry_s=0.05)
    assert len(sent) >= 3 and cmd._waiting == {}


def test_replay_paths_follow_process_order(start):
    """재생 자료: LOT 경로는 시각 순이고 공정 순서(선반 -> ... -> 검사)대로 지나며, 가공 설비는 그 공정의 설비다.
    출하는 끝이고, 누적 양품의 마지막 값은 결과의 양품 수와 같다."""
    cfg, _, st = start
    r = twin.run_condition(cfg, st, "extra_grinder", 2)
    rp = r["replay"]
    proc = {m["id"]: m["process"] for m in rp["machines"]}
    order = {p: i for i, p in enumerate(rp["processes"])}
    assert "G-02" in proc and rp["good_cum"][-1] == r["good"]
    assert len(rp["good_cum"]) == round(rp["minutes"] / rp["bin_min"])
    moved = 0
    for lot in rp["lots"]:
        ts = [t for t, _ in lot["path"]]
        assert ts == sorted(ts) and all(0 <= t <= rp["minutes"] for t in ts)
        seen = -1
        for i, (_, pos) in enumerate(lot["path"]):
            if pos == "X":
                assert i == len(lot["path"]) - 1
            if pos.startswith(("Q:", "R:")):
                p = pos[2:] if pos[0] == "Q" else proc[pos[2:]]
                assert order[p] >= seen
                seen = order[p]
        moved += len(lot["path"]) > 1
    assert moved > 0
    for m, ch in rp["states"].items():
        assert ch[0][0] == 0.0 and [t for t, _ in ch] == sorted(t for t, _ in ch), m


def test_api_runs_experiment_and_rejects_second_run(start):
    import time

    from fastapi.testclient import TestClient

    from backend.app import app
    cfg, _, st = start
    app.state.repo, app.state.commander, app.state.start_mes_loop = _Repo(cfg, st), _Commander(st.snap), False
    try:
        with TestClient(app) as c:
            opts = c.get("/api/twin/options").json()
            assert [x["id"] for x in opts["conditions"]] == list(twin.CONDITIONS)
            assert c.post("/api/twin/runs", json={"condition": "nope", "days": 1}).status_code == 422
            assert c.post("/api/twin/runs", json={"condition": "order_edd", "days": 2}).status_code == 422
            assert c.post("/api/twin/runs", json={"condition": "order_edd", "days": 1}).status_code == 202
            second = c.post("/api/twin/runs", json={"condition": "order_edd", "days": 1}).status_code
            for _ in range(300):
                job = c.get("/api/twin/runs/latest").json()
                if job["status"] in ("done", "error"):
                    break
                time.sleep(0.1)
            assert job["status"] == "done", job["error"]
            assert second == 409
            assert job["baseline"]["condition"]["label"] == "현재 조건"
            assert job["variant"]["condition"]["scheduling"] == "납기 빠른 순(EDD)"
            assert "replay" not in job and "replay" not in job["baseline"]
            rep = c.get("/api/twin/runs/latest/replay").json()
            assert rep["id"] == job["id"] and rep["baseline"]["lots"] and rep["variant"]["states"]
    finally:
        del app.state.repo, app.state.commander, app.state.start_mes_loop
        if hasattr(app.state, "twin_jobs"):
            del app.state.twin_jobs


# ---- 실제 DB: twin_rows가 MemRepo와 같은 상태를 읽는지 ----
@pytest.mark.skipif(not __import__("conftest").ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 시험 건너뜀")
def test_twin_rows_from_pg_match_memrepo(start):
    """과거 데이터 생성과 같은 방법으로 시험용 DB에 쓰고, twin_rows(cut)로 다시 읽어 실은 상태가 같은지 본다.
    cut 뒤의 행(하루 더 돌린 것)은 아직 일어나지 않은 것으로 걸러져야 한다."""
    import psycopg

    from backend.history_main import COLUMNS, DbSink
    from backend.repo import PgRepo
    from conftest import fresh_db
    cfg, run, st = start
    cut = cfg.factory_time(st.snap["t"])
    with fresh_db("factory_test_twin") as url:
        with psycopg.connect(url) as conn:
            sink = DbSink(conn, cfg, "t")
            later = simulate(cfg, START_DAYS + 1, sinks=[sink], tick_min=10)   # 같은 시드: 앞 4일은 run과 같다
            sink.flush()
            with conn.cursor() as cur:
                for table, rows in later.repo.table_rows().items():
                    with cur.copy(f"COPY {table} ({COLUMNS[table]}) FROM STDIN") as cp:
                        for row in rows:
                            cp.write_row(row)
            conn.commit()
        repo = PgRepo(url, last_seq=len(cfg.processes))
        try:
            rows = repo.twin_rows(cut)
        finally:
            repo.close()
    got = twin.load_repo(cfg, twin.TwinState(snap=st.snap, rows=rows))
    want = twin.load_repo(cfg, st)
    # 아직 설비에 보내지 않은 작업지시의 계획 시각은 DB에 최신 값만 있다(cut 뒤 재스케줄로 바뀜). 트윈은 시작할 때
    # 남은 작업을 다시 계획하므로(twin.run) 결과에 영향이 없다. 그 값과 그 값으로 정해지는 순서는 빼고 비교한다
    def wos(repo):
        return sorted(({**r, "planned_start": None} if not r["dispatched"] else r for r in repo.open_wos()),
                      key=lambda r: r["wo_id"])
    g, w = wos(got), wos(want)
    bad = [(a["wo_id"], k, a[k], b[k]) for a, b in zip(g, w) for k in a if a[k] != b[k]]
    assert not bad and len(g) == len(w), bad[:5]
    # 재고 배정 수량(allocated)은 DB에 최신 값만 있어 cut 시각으로 되돌리지 못한다(알려진 한계, 결정 0025).
    # 실제 실험은 cut과 DB를 읽는 때의 차이가 공장 시간 몇 분이라 작다. 여기서는 하루 뒤라 빼고 비교한다
    from dataclasses import replace
    assert ([replace(g, allocated=0) for g in got.order_goods()]
            == [replace(g, allocated=0) for g in want.order_goods()])
    assert got.material_status() == want.material_status()
    by_m = lambda rows: sorted(rows, key=lambda r: r["machine_id"])  # noqa: E731
    assert by_m(got.machines_now()) == by_m(want.machines_now())
    assert got.lot_insp == want.lot_insp
