"""이어 돌리기: 중간에 껐다 켜도, 한 번도 끄지 않은 것과 발행 내용이 똑같아야 한다."""
import json

from simulator import config
from simulator.core import Factory, FaultCommand, WorkOrder
from simulator.journal import Journal, config_fingerprint, replay
from simulator.mqtt_io import MqttSink
from simulator.runner import RealtimeRunner

CFG = config.load()
FP = config_fingerprint(CFG.raw)
DAY = 24 * 60


class FakeClient:
    """MQTT 대신 발행 내용을 모은다."""
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload, qos=0):
        self.sent.append((topic, payload))


def lot(lot_id, product, qty, machines):
    return [WorkOrder(f"{lot_id}-{i + 1}", lot_id, i + 1, p, m, product, qty, f"RB-{lot_id}")
            for i, (p, m) in enumerate(zip(CFG.processes, machines))]


# 공장 시각(분) → 그때 받은 작업지시
SCHEDULE = {
    0: lot("L1", "A", 30, ["L-01", "M-01", "G-01", "Q-01"]) + lot("L2", "C", 40, ["L-02", "M-02", "G-01", "Q-01"]),
    700: lot("L3", "B", 50, ["L-01", "M-02", "G-01", "Q-01"]) + [FaultCommand("f1", "M-02", "bearing")],
    900: [FaultCommand("f2", "G-01", "breakdown")],
    DAY + 100: lot("L4", "A", 45, ["L-02", "M-01", "G-01", "Q-01"]),
}
STOP_AT = DAY + 100   # 이 시각 작업지시를 받은 직후, 공장에 넣기 전에 꺼진다
END = 3 * DAY


def make(client, journal=None, mute_before=0.0):
    sink = MqttSink(client, CFG)
    sink.mute_before = mute_before
    factory = Factory(CFG, sink)
    runner = RealtimeRunner(factory, 10, CFG.speed_options,
                            on_tick=(lambda t, s: journal.clock(t)) if journal else None,
                            on_submit=journal.submitted if journal else None)
    return sink, factory, runner


def receive(runner, journal, t):
    for wo in SCHEDULE.get(t, []):
        if journal:
            journal.received(wo)
        runner.submit(wo)


def test_restart_gives_same_output_as_never_stopping(tmp_path):
    # 기준: 한 번도 끄지 않고 끝까지
    ref = FakeClient()
    sink, factory, runner = make(ref)
    sink.run_id = "run"
    while factory.now < END:
        receive(runner, None, int(factory.now))
        runner.step()

    # 1차: STOP_AT에서 작업지시를 받기만 하고 꺼진다
    first = FakeClient()
    j1 = Journal(tmp_path, FP)
    sink, factory, runner = make(first, j1)
    sink.run_id = j1.restored.run_id
    while True:
        receive(runner, j1, int(factory.now))
        if factory.now == STOP_AT:
            break
        runner.step()
    j1.close()

    # 2차: 다시 켜서 기록대로 복원한 뒤 이어 간다
    second = FakeClient()
    j2 = Journal(tmp_path, FP)
    r = j2.restored
    assert r.run_id == j1.restored.run_id and r.resume_t == STOP_AT
    assert [wo.wo_id for wo in r.pending] == [wo.wo_id for wo in SCHEDULE[STOP_AT]]
    sink, factory, runner = make(second, j2, mute_before=r.resume_t)
    sink.run_id = r.run_id
    replay(factory, r)
    assert factory.now == STOP_AT and second.sent == []   # 복원하는 동안은 아무것도 발행하지 않는다
    for wo in r.pending:
        runner.submit(wo)
    while factory.now < END:
        if factory.now != STOP_AT:   # STOP_AT 것은 1차에서 이미 받았다
            receive(runner, j2, int(factory.now))
        runner.step()

    def rename(sent):
        return [(t, p.replace(j1.restored.run_id, "run")) for t, p in sent]
    assert rename(first.sent + second.sent) == ref.sent
    # 내용이 실제로 있는지(빈 결과끼리 같은 것이 아님)
    events = [json.loads(p) for t, p in ref.sent if t.endswith("/event")]
    assert sum(e["type"] == "wo_done" for e in events) >= 12
    assert {e["cause"] for e in events if e["type"] == "breakdown"} >= {"bearing", "random"}


def test_new_state_dir_starts_fresh(tmp_path):
    j = Journal(tmp_path, FP)
    assert j.restored.is_new and j.restored.fingerprint == FP
    j.close()
    # 다시 열어도 실행 ID는 같다
    assert Journal(tmp_path, FP).restored.run_id == j.restored.run_id


def test_half_written_last_line_is_ignored(tmp_path):
    j = Journal(tmp_path, FP)
    wo = SCHEDULE[0][0]
    j.received(wo)
    j.submitted(0, wo)
    j.speed(30)
    j.close()
    with open(tmp_path / "journal.jsonl", "a", encoding="utf-8") as f:
        f.write('{"k": "recv", "wo": {"wo_id"')
    r = Journal(tmp_path, FP).restored
    assert [(t, w.wo_id) for t, w in r.submits] == [(0, wo.wo_id)]
    assert r.pending == [] and r.speed == 30


def test_changed_config_is_detected(tmp_path):
    Journal(tmp_path, FP).close()
    assert Journal(tmp_path, "other").restored.fingerprint == FP


def test_pause_state_is_restored(tmp_path):
    j = Journal(tmp_path, FP)
    j.pause(True)
    j.close()
    assert Journal(tmp_path, FP).restored.paused
    j2 = Journal(tmp_path, FP)
    j2.pause(False)
    j2.close()
    assert not Journal(tmp_path, FP).restored.paused


def test_fingerprint_ignores_twin_settings():
    """디지털 트윈 설정(시뮬레이터가 읽지 않음)을 바꿔도 이어 돌리기 지문은 같다."""
    raw = {k: v for k, v in CFG.raw.items() if k != "twin"}
    assert config_fingerprint(raw) == config_fingerprint({**raw, "twin": {"tick_min": 99}})
    assert config_fingerprint(raw) != config_fingerprint({**raw, "seed": raw["seed"] + 1})


def test_fingerprint_ignores_viewer_settings():
    """볼 때만 돌기 설정(결정 0034)은 공장 결과와 무관하다: 바꿔도 지문이 같아 이어 돌릴 수 있다."""
    raw = {k: v for k, v in CFG.raw.items() if k != "viewer"}
    assert config_fingerprint(raw) == config_fingerprint({**raw, "viewer": {"start_paused": False, "idle_pause_s": 1}})
    assert CFG.raw["viewer"]["start_paused"] is True   # 켤 때 항상 멈춘 채로
