"""예지보전 모델(ml) 시험: 메모리에서 60일을 돌려 학습하고 점수를 낸다."""
import pickle

import pytest
from ml.features import HourlyBuilder
from ml.model import PdmModel, score_all

from backend.history import simulate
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
    cfg = config.load()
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
