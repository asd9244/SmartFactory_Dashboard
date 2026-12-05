from datetime import datetime

from collector.parse import ClockRow, EventRow, SensorRow, TruthRow, parse

TS = "2026-12-01T06:01:00+09:00"


def test_sensor():
    r = parse("factory/plant1/machining/line1/L-01/vibration_rms", f'{{"ts": "{TS}", "value": 1.23}}'.encode())
    assert r == SensorRow(datetime.fromisoformat(TS), "L-01", "vibration_rms", 1.23)


def test_event():
    r = parse("factory/plant1/machining/line1/L-01/event",
              f'{{"ts": "{TS}", "event_id": "ab12-7", "type": "state", "state": "RUN"}}'.encode())
    assert r == EventRow(datetime.fromisoformat(TS), "L-01", "state", "ab12-7", None, None, {"state": "RUN"})


def test_event_with_work_order_and_lot():
    payload = (f'{{"ts": "{TS}", "event_id": "ab12-8", "type": "part_done", "wo_id": "T1-L1-1", '
               f'"lot_id": "T1-L1", "piece": 3, "product": "A"}}').encode()
    r = parse("factory/plant1/machining/line1/L-01/event", payload)
    assert (r.event_type, r.event_id, r.wo_id, r.lot_id) == ("part_done", "ab12-8", "T1-L1-1", "T1-L1")
    assert r.data["piece"] == 3


def test_event_without_id_is_rejected():
    import pytest
    with pytest.raises(KeyError):
        parse("factory/plant1/machining/line1/L-01/event", f'{{"ts": "{TS}", "type": "state"}}'.encode())


def test_truth():
    r = parse("factory/plant1/sim/truth", f'{{"ts": "{TS}", "kind": "defect", "machine": "L-01"}}'.encode())
    assert r == TruthRow(datetime.fromisoformat(TS), "defect", {"machine": "L-01"})


def test_clock():
    r = parse("factory/plant1/sim/clock", f'{{"ts": "{TS}", "speed": 60}}'.encode())
    assert r == ClockRow(datetime.fromisoformat(TS), 60.0)


def test_commands_and_unknown_ignored():
    assert parse("factory/plant1/sim/cmd/speed", b'{"speed": 10}') is None
    assert parse("other/topic", b"{}") is None


def test_timezone_kept():
    r = parse("factory/plant1/machining/line1/L-01/spindle_temp", f'{{"ts": "{TS}", "value": 40}}'.encode())
    assert r.ts.utcoffset().total_seconds() == 9 * 3600
