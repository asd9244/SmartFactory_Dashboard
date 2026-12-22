"""예지보전 모델(ml) 시험: 메모리에서 60일을 돌려 학습하고 점수를 낸다."""
import pickle

import pytest
from ml.features import HourlyBuilder
from ml.model import PdmModel, score_all

from backend.history import history_config, simulate
from simulator import config

DAYS = 60


def _train(cfg):
    b = HourlyBuilder.for_config(cfg)
    simulate(cfg, DAYS, sinks=[b])
    b.flush()
    model = PdmModel.train(b.rows, b.marks, {m.id: m.process for m in cfg.machines}, cfg.raw.get("pdm"))
    return b, model


@pytest.fixture(scope="module")
def trained():
    cfg = history_config(config.load())   # 실제 학습 데이터(과거 데이터)와 같은 배정 방식(EDD, 결정 0023)
    b, model = _train(cfg)
    return cfg, b, model, score_all(model, b.rows)


def test_hour_rows_are_full_machining_hours(trained):
    _, b, _, _ = trained
    assert b.rows
    assert all(r.n == 60 for r in b.rows)


def test_same_seed_same_model(trained):
    cfg, _, model, scores = trained
    b2, model2 = _train(cfg)
    assert model2.thr == model.thr
    assert pickle.dumps(score_all(model2, b2.rows)) == pickle.dumps(scores)


def test_caution_before_every_bearing_breakdown(trained):
    """학습 기간의 베어링 고장마다 그 전 가공 120시간 안에 주의 이상이 있었다(고장 기록만 씀, 정답 표 안 씀)."""
    _, b, _, scores = trained
    bks = [m for m in b.marks if m.type == "breakdown" and m.cause == "bearing"]
    assert bks, "60일 안에 베어링 고장이 있어야 시험이 뜻이 있다"
    for bk in bks:
        before = [s for s, r in zip(scores, b.rows)
                  if r.machine == bk.machine and bk.run_h - 120 <= r.run_h <= bk.run_h]
        assert any(s.level >= 1 for s in before), f"{bk.machine} {bk.t} 고장 전 경보 없음"


def test_normal_machines_rarely_alarm(trained):
    """베어링·냉각 고장이 없는 선반은 거의 경보를 내지 않는다."""
    cfg, b, _, scores = trained
    lathes = {m.id for m in cfg.machines if m.process == "선반"}
    lathe_scores = [s for s in scores if s.machine in lathes]
    assert lathe_scores
    assert sum(s.alarm for s in lathe_scores) / len(lathe_scores) < 0.01


def test_usual_value_matches_sensor_profile(trained):
    """평소 값(새 공구, 데워진 상태)은 설정의 제품별 기본값과 거의 같고, 공구가 닳으면 진동의 평소 값이 오른다."""
    cfg, _, model, _ = trained
    prof = cfg.raw["sensor_profiles"]
    for mid, metric, key in (("L-01", "spindle_current", "base"), ("M-01", "spindle_temp", "running"),
                             ("G-01", "coolant_temp", "running")):
        process = cfg.machine(mid).process
        for p in ("A", "B", "C"):
            assert model.usual(mid, metric, p) == pytest.approx(prof[process][metric][key][p], abs=0.15)
    assert model.usual("L-01", "vibration_rms", "A", 200) > model.usual("L-01", "vibration_rms", "A") + 0.3
    assert model.usual("Q-01", "diameter", "A") is None


def test_sensor_limits_api(trained):
    """센서 화면의 경보 기준: 주의 기준 = 평소 값 + 모델의 주의 폭, 고장 원인별 조짐 문장(설정 값에서 만든다)."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from backend.app import app

    _, _, model, _ = trained
    app.state.repo, app.state.commander, app.state.start_mes_loop = object(), object(), False
    app.state.pdm = SimpleNamespace(enabled=True, model=model)
    try:
        with TestClient(app) as c:
            m01 = {x["metric"]: x for x in c.get("/api/machines/M-01/sensor-limits").json()}
            g01 = {x["metric"]: x for x in c.get("/api/machines/G-01/sensor-limits").json()}
            q01 = {x["metric"]: x for x in c.get("/api/machines/Q-01/sensor-limits").json()}
            assert c.get("/api/machines/X-9/sensor-limits").status_code == 404
            sim = c.get("/api/sim").json()
    finally:
        del app.state.repo, app.state.commander, app.state.start_mes_loop, app.state.pdm
    v = m01["vibration_rms"]
    assert v["hours"] == 3 and v["margin"] == pytest.approx(model.thr["M-01"]["vibration_rms"])
    for p in v["products"]:
        assert p["caution"] == pytest.approx(p["usual"] + v["margin"])
        assert p["usual_worn"] > p["usual"]
    assert any("베어링" in s and "+2" in s for s in v["signs"])
    assert any("공구 마모" in s for s in v["signs"])
    assert m01["spindle_temp"]["products"][0]["usual_worn"] is None
    assert g01["coolant_temp"]["hours"] == 2 and any("+12" in s for s in g01["coolant_temp"]["signs"])
    a = next(p for p in q01["diameter"]["products"] if p["product"] == "A")
    assert (a["low"], a["high"]) == (pytest.approx(19.98), pytest.approx(20.02))
    assert sim["lot_defect_alert"] == 0.05 and sim["list_rows"] == 10
