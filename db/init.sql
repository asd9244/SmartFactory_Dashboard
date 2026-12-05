-- 처음 DB를 만들 때 한 번 실행된다. 표와 열 설명은 docs/db-schema.md에도 있다.
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE sensor_reading (
    ts          timestamptz      NOT NULL,
    machine_id  text             NOT NULL,
    metric      text             NOT NULL,
    value       double precision NOT NULL
);
SELECT create_hypertable('sensor_reading', by_range('ts', INTERVAL '7 days'));
CREATE INDEX sensor_reading_machine_metric_ts ON sensor_reading (machine_id, metric, ts DESC);
COMMENT ON TABLE  sensor_reading            IS '설비 센서 요약값. 가동 중에 공장 시간 1분마다 1건';
COMMENT ON COLUMN sensor_reading.ts         IS '공장 시각';
COMMENT ON COLUMN sensor_reading.machine_id IS '설비 ID (예: L-01)';
COMMENT ON COLUMN sensor_reading.metric     IS '센서 이름 (vibration_rms, spindle_current, spindle_temp 등)';
COMMENT ON COLUMN sensor_reading.value      IS '센서 값. 단위는 config/factory.yaml의 sensors.unit';

CREATE TABLE machine_event (
    ts          timestamptz NOT NULL,
    machine_id  text        NOT NULL,
    event_type  text        NOT NULL,
    data        jsonb       NOT NULL DEFAULT '{}'
);
CREATE INDEX machine_event_machine_ts ON machine_event (machine_id, ts DESC);
COMMENT ON TABLE  machine_event            IS '설비 이벤트: 상태 변화, 가공 완료 등';
COMMENT ON COLUMN machine_event.ts         IS '공장 시각';
COMMENT ON COLUMN machine_event.machine_id IS '설비 ID';
COMMENT ON COLUMN machine_event.event_type IS 'state(상태 변화) | part_done(가공 완료)';
COMMENT ON COLUMN machine_event.data       IS '이벤트 내용. state: {"state": RUN(가동)|IDLE(대기)|HANDOVER(교대 인수인계 정지)|OFF(비근무)}, part_done: {"product", "count"}';

CREATE TABLE sim_clock (
    id          smallint         PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    factory_ts  timestamptz      NOT NULL,
    speed       double precision NOT NULL,
    updated_at  timestamptz      NOT NULL DEFAULT now()
);
COMMENT ON TABLE  sim_clock            IS '시뮬레이터의 현재 공장 시각. 한 줄만 있다';
COMMENT ON COLUMN sim_clock.factory_ts IS '현재 공장 시각';
COMMENT ON COLUMN sim_clock.speed      IS '현재 배속 (현실 1초 = 공장 몇 분)';
COMMENT ON COLUMN sim_clock.updated_at IS '마지막 갱신 현실 시각 (시뮬레이터가 살아 있는지 판단용)';
