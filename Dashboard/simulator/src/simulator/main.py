"""실시간 모드: 시뮬레이터 핵심 + MQTT 발행."""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time

from . import config
from . import opcua_io
from .core import Factory
from . import errlog
from .journal import Journal, config_fingerprint, replay
from .mqtt_io import (MqttSink, fault_cmd_topic, make_client, parse_fault, parse_workorder, snapshot_cmd_topic,
                      snapshot_topic, speed_cmd_topic, start, workorder_ack_topic, workorder_cmd_topic)
from .runner import RealtimeRunner

log = logging.getLogger("simulator")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = config.load()
    errlog.install("simulator", cfg)
    state_dir = os.environ.get("SIM_STATE_DIR")
    # 저널이 있으면 시뮬레이터가 꺼져 있던 동안의 작업지시를 브로커가 모아 두도록 고정 세션으로 붙는다.
    # 붙는 것(start)은 수신 함수를 단 뒤에 한다
    client = make_client("simulator", clean_session=not state_dir)
    ua_server = None
    if opcua_io.settings(cfg).get("enabled", False):
        # 6일차(결정 0026): 센서값·설비 사건은 OPC UA 서버로. 엣지 게이트웨이가 읽어 MQTT로 낸다
        ua_server = opcua_io.OpcUaServer(cfg)
        ua_server.start()
        sink = opcua_io.OpcUaSink(client, cfg, ua_server)
    else:
        sink = MqttSink(client, cfg)
    speed = float(os.environ.get("SIM_SPEED") or cfg.speed_default)

    journal = None
    if state_dir:
        fp = config_fingerprint(cfg.raw)
        journal = Journal(state_dir, fp)
        r = journal.restored
        sink.run_id = r.run_id
        if not r.is_new:
            if r.fingerprint != fp:
                log.warning("설정 파일이 처음 켰을 때와 다릅니다. 이어 돌린 결과가 전과 어긋날 수 있습니다. "
                            "처음부터 다시 하려면 docker compose down -v")
            sink.mute_before = r.resume_t   # 공장을 만들 때 나오는 기록(0분)부터 막아야 한다
            if r.speed is not None and r.speed in cfg.speed_options:
                speed = r.speed
    factory = Factory(cfg, sink)
    if journal and not journal.restored.is_new:
        t0 = time.monotonic()
        n = replay(factory, journal.restored)
        log.info("이어 돌리기: 입력 %d건을 다시 넣어 %s까지 복원 (%.1f초)",
                 n, cfg.factory_time(factory.now).isoformat(), time.monotonic() - t0)

    clock_every = cfg.clock_interval_min

    def on_tick(t: float, s: float) -> None:
        if int(t) % clock_every == 0:
            sink.clock(t, s)
        if journal:  # 이 시각 앞까지는 발행을 마쳤다(OPC UA면 게이트웨이가 확인한 사건 앞까지만)
            journal.clock(ua_server.safe_clock(t) if ua_server else t)

    # 멈춘 동안에는 1초마다 배속 0(= 멈춤)으로 공장 시각을 알린다. 화면은 이것으로 멈춘 것을 안다
    runner = RealtimeRunner(factory, speed, cfg.speed_options, on_tick=on_tick,
                            on_submit=journal.submitted if journal else None,
                            on_pause=lambda t: sink.clock(t, 0),
                            hold=(lambda: not ua_server.alive) if ua_server else None)
    # 멈춘 채로 꺼졌으면 멈춘 채로 켠다. 설정 viewer.start_paused면 항상 멈춘 채로 켠다(결정 0034: 사람이 눌러야 돈다)
    if (journal and journal.restored.paused) or (cfg.raw.get("viewer") or {}).get("start_paused", False):
        runner.set_paused(True)
    if journal:
        for item in journal.restored.pending:  # 받았지만 넣기 전에 꺼진 작업지시·고장 명령
            runner.submit(item)

    def on_cmd(_c, _u, msg):
        try:
            body = json.loads(msg.payload)
            if "paused" in body:              # 멈춤·다시 흐름: {"paused": true|false}
                p = runner.set_paused(bool(body["paused"]))
                log.info("공장 시간 %s", "멈춤" if p else "다시 흐름")
                if journal:
                    journal.pause(p)
                return
            new = runner.set_speed(float(body["speed"]))
            log.info("배속 변경: %s", new)
            if journal:
                journal.speed(new)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 배속 명령 %r: %s", msg.payload, e)

    def on_workorder(_c, _u, msg):
        try:
            wo = parse_workorder(msg.payload)
            if journal:
                journal.received(wo)  # 수신 확인(PUBACK)은 이 함수가 끝난 뒤 나간다
            runner.submit(wo)         # 같은 작업지시를 다시 받으면 공장이 무시한다
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 작업지시 %r: %s", msg.payload[:200], e)
            return
        # 저널에 적은 뒤 백엔드에 받았다고 알린다. 다시 받은 것에도 알린다(앞선 확인이 사라졌을 수 있다). 결정 0033
        client.publish(workorder_ack_topic(cfg), json.dumps({"wo_id": wo.wo_id}), qos=1)

    client.message_callback_add(speed_cmd_topic(cfg), on_cmd)
    def on_fault(_c, _u, msg):
        try:
            cmd = parse_fault(msg.payload)
            if journal:
                journal.received(cmd)
            runner.submit(cmd)
            log.info("고장 명령: %s %s", cmd.machine, cmd.kind)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 고장 명령 %r: %s", msg.payload[:200], e)

    answered: set[str] = set()   # 백엔드는 답이 올 때까지 같은 요청을 다시 보낸다: 한 번만 답한다

    def on_snapshot(_c, _u, msg):
        """디지털 트윈: 다음 1분 경계에서 지금 상태 요약을 보낸다(결정 0025). 저널에는 적지 않는다(공장을 바꾸지 않음)."""
        try:
            req = str(json.loads(msg.payload)["req"])
        except (ValueError, KeyError, TypeError) as e:
            log.warning("잘못된 상태 요약 요청 %r: %s", msg.payload[:200], e)
            return
        if req in answered:
            return
        answered.add(req)

        def reply(f: Factory) -> None:
            body = {"req": req, "run_id": sink.run_id, "snapshot": f.snapshot()}
            client.publish(snapshot_topic(cfg), json.dumps(body, ensure_ascii=False, allow_nan=False), qos=1)
        runner.call(reply)

    client.message_callback_add(workorder_cmd_topic(cfg), on_workorder)
    client.message_callback_add(fault_cmd_topic(cfg), on_fault)
    client.message_callback_add(snapshot_cmd_topic(cfg), on_snapshot)
    subs = [(speed_cmd_topic(cfg), 1), (workorder_cmd_topic(cfg), 1), (fault_cmd_topic(cfg), 1),
            (snapshot_cmd_topic(cfg), 0)]
    client.on_connect = lambda c, *_: c.subscribe(subs)  # 브로커가 재시작돼 다시 붙어도 구독을 되살린다
    start(client, os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883")))

    if ua_server:
        # 게이트웨이가 구독하기 전에 낸 값은 아무도 받지 않는다(1일차에 수집기 준비를 기다린 것과 같은 이유)
        wait = float(opcua_io.settings(cfg).get("wait_subscriber_s", 60))
        if not ua_server.wait_for_subscriber(wait, min_items=len(cfg.machines)):
            log.warning("엣지 게이트웨이가 %g초 안에 구독하지 않음: 그냥 시작한다(그동안의 센서·사건은 잃는다)", wait)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("시작: 설비 %d대, 배속 %s, 시드 %s%s", len(cfg.machines), runner.speed, cfg.seed,
             " (멈춘 채로)" if runner.paused else "")
    runner.run(stop)
    if ua_server:
        if ua_server.alive:   # 게이트웨이가 없으면 기다려도 못 보낸다(이어 돌리기 시각이 그 앞이라 다음에 다시 낸다)
            try:
                ua_server.flush()
            except TimeoutError:
                log.warning("끄기 전에 OPC UA로 다 내지 못함: 다음에 켤 때 다시 냅니다")
        ua_server.stop()
    if journal:
        journal.close()
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
