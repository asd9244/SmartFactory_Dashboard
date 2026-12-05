from datetime import datetime, timedelta

import pytest

from backend.oee import compute, state_minutes

T0 = datetime.fromisoformat("2026-12-01T08:00:00+09:00")


def at(m):
    return T0 + timedelta(minutes=m)


def test_state_minutes():
    ch = [(at(30), "RUN"), (at(100), "SETUP"), (at(120), "RUN")]
    assert state_minutes(ch, "HANDOVER", T0, at(200)) == {"HANDOVER": 30, "RUN": 150, "SETUP": 20}


def test_state_minutes_uses_state_before_window_and_ignores_outside():
    ch = [(at(-10), "IDLE"), (at(50), "RUN"), (at(300), "IDLE")]
    assert state_minutes(ch, "RUN", T0, at(100)) == {"IDLE": 50, "RUN": 50}


def test_oee_definition():
    # 하루 1440분 = 인수인계 60(계획 정지) + 가공 1000 + 셋업 80 + 짧은 정지 20 + 대기 280
    mins = {"HANDOVER": 60, "RUN": 1000, "SETUP": 80, "MINOR_STOP": 20, "IDLE": 280}
    r = compute(mins, std_total_min=900, produced=225, inspected=200, good=196)
    assert r.planned_min == 1380                      # 인수인계는 계획 가동 시간에서 뺀다
    assert r.availability == pytest.approx(1000 / 1380)
    assert r.performance == pytest.approx(0.9)        # 표준 900분 / 실제 1000분(공구 마모로 느려짐)
    assert r.quality == pytest.approx(0.98)
    assert r.oee == pytest.approx(1000 / 1380 * 0.9 * 0.98)
    assert r.idle_share == pytest.approx(280 / 1380)
    assert r.losses == {"SETUP": 80, "MINOR_STOP": 20, "IDLE": 280}


def test_oee_unknown_parts_are_none():
    r = compute({"HANDOVER": 30}, 0, 0, 0, 0)
    assert r.planned_min == 0 and r.availability is None and r.oee is None
    r = compute({"RUN": 100}, 100, 25, 0, 0)          # 아직 검사한 제품이 없음
    assert r.availability == 1 and r.performance == 1 and r.quality is None and r.oee is None
