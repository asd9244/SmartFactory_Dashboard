from datetime import datetime

from collector.parse import ClockRow, EventRow, SensorRow, parse

TS = "2026-12-01T06:01:00+09:00"


def test_sensor():
    r = parse("factory/plant1/machining/line1/L-01/vibration_rms", f'{{"ts": "{TS}", "value": 1.23}}'.encode())
    assert r == SensorRow(datetime.fromisoformat(TS), "L-01", "vibration_rms", 1.23)


def test_event():
    r = parse("factory/plant1/machining/line1/L-01/event", f'{{"ts": "{TS}", "type": "state", "state": "RUN"}}'.encode())
    assert r == EventRow(datetime.fromisoformat(TS), "L-01", "state", {"state": "RUN"})


def test_clock():
    r = parse("factory/plant1/sim/clock", f'{{"ts": "{TS}", "speed": 60}}'.encode())
    assert r == ClockRow(datetime.fromisoformat(TS), 60.0)


def test_commands_and_unknown_ignored():
    assert parse("factory/plant1/sim/cmd/speed", b'{"speed": 10}') is None
    assert parse("other/topic", b"{}") is None


def test_timezone_kept():
    r = parse("factory/plant1/machining/line1/L-01/spindle_temp", f'{{"ts": "{TS}", "value": 40}}'.encode())
    assert r.ts.utcoffset().total_seconds() == 9 * 3600
