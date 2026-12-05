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
    event_id    text        NOT NULL UNIQUE,
    wo_id       text,
    lot_id      text,
    data        jsonb       NOT NULL DEFAULT '{}'
);
CREATE INDEX machine_event_machine_ts ON machine_event (machine_id, ts DESC);
CREATE INDEX machine_event_type_ts ON machine_event (event_type, ts);
CREATE INDEX machine_event_wo ON machine_event (wo_id) WHERE wo_id IS NOT NULL;
CREATE INDEX machine_event_lot ON machine_event (lot_id) WHERE lot_id IS NOT NULL;
COMMENT ON TABLE  machine_event            IS '설비 이벤트: 상태 변화, 작업지시 시작·완료, 가공 완료, 공구 교체';
COMMENT ON COLUMN machine_event.ts         IS '공장 시각';
COMMENT ON COLUMN machine_event.machine_id IS '설비 ID';
COMMENT ON COLUMN machine_event.event_type IS 'state | wo_start | wo_done | part_done | tool_change';
COMMENT ON COLUMN machine_event.event_id   IS '이벤트 고유 번호(시뮬레이터 실행 ID-순번). 같은 이벤트가 두 번 와도 한 번만 저장';
COMMENT ON COLUMN machine_event.wo_id      IS '관련 작업지시 ID (없으면 NULL)';
COMMENT ON COLUMN machine_event.lot_id     IS '관련 제품 LOT ID (없으면 NULL)';
COMMENT ON COLUMN machine_event.data       IS '이벤트 내용. docs/db-schema.md 참고';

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

CREATE TABLE customer_order (
    order_id    text        PRIMARY KEY,
    customer    text        NOT NULL,
    product     text        NOT NULL,
    qty         integer     NOT NULL CHECK (qty > 0),
    due_ts      timestamptz NOT NULL,
    created_ts  timestamptz NOT NULL,
    source      text        NOT NULL DEFAULT 'temp'
);
COMMENT ON TABLE  customer_order            IS '고객 주문. 2일차에는 설정 파일의 임시 주문(source=temp), 3일차부터 ERP 주문';
COMMENT ON COLUMN customer_order.order_id   IS '주문 ID (임시 주문: T<날짜>-<번호>)';
COMMENT ON COLUMN customer_order.customer   IS '고객';
COMMENT ON COLUMN customer_order.product    IS '제품 코드 (A, B, C)';
COMMENT ON COLUMN customer_order.qty        IS '주문 수량(개)';
COMMENT ON COLUMN customer_order.due_ts     IS '납기 (공장 시각)';
COMMENT ON COLUMN customer_order.created_ts IS '주문 시각 (공장 시각)';
COMMENT ON COLUMN customer_order.source     IS '주문 출처: temp(임시 주문)';

CREATE TABLE product_lot (
    lot_id       text        PRIMARY KEY,
    order_id     text        NOT NULL REFERENCES customer_order,
    product      text        NOT NULL,
    qty          integer     NOT NULL CHECK (qty > 0),
    material_lot text        NOT NULL,
    created_ts   timestamptz NOT NULL
);
COMMENT ON TABLE  product_lot              IS '제품 LOT: 주문을 최대 50개로 나눈 묶음. LOT 하나가 공정 4개를 함께 거친다';
COMMENT ON COLUMN product_lot.lot_id       IS '제품 LOT ID (<주문 ID>-L<번호>)';
COMMENT ON COLUMN product_lot.order_id     IS '어느 주문의 LOT인지';
COMMENT ON COLUMN product_lot.product      IS '제품 코드';
COMMENT ON COLUMN product_lot.qty          IS 'LOT 수량(개)';
COMMENT ON COLUMN product_lot.material_lot IS '쓴 환봉 LOT 번호. 2일차에는 재고 제한 없는 가상 번호';
COMMENT ON COLUMN product_lot.created_ts   IS '만든 시각 (공장 시각)';

CREATE TABLE work_order (
    wo_id         text        PRIMARY KEY,
    lot_id        text        NOT NULL REFERENCES product_lot,
    seq           integer     NOT NULL,
    process       text        NOT NULL,
    machine_id    text        NOT NULL,
    product       text        NOT NULL,
    qty           integer     NOT NULL,
    planned_start timestamptz NOT NULL,
    planned_end   timestamptz NOT NULL,
    created_ts    timestamptz NOT NULL,
    dispatched_ts timestamptz,
    UNIQUE (lot_id, seq)
);
CREATE INDEX work_order_machine ON work_order (machine_id, planned_end DESC);
CREATE INDEX work_order_undispatched ON work_order (created_ts) WHERE dispatched_ts IS NULL;
COMMENT ON TABLE  work_order               IS '작업지시: 제품 LOT 하나의 공정 하나를 설비 하나에서 한다. 진행 상황은 machine_event에서 계산';
COMMENT ON COLUMN work_order.wo_id         IS '작업지시 ID (<LOT ID>-<공정 순번>)';
COMMENT ON COLUMN work_order.lot_id        IS '제품 LOT';
COMMENT ON COLUMN work_order.seq           IS '공정 순번 (1 선반, 2 밀링, 3 연마, 4 검사)';
COMMENT ON COLUMN work_order.process       IS '공정 이름';
COMMENT ON COLUMN work_order.machine_id    IS '배정한 설비';
COMMENT ON COLUMN work_order.product       IS '제품 코드';
COMMENT ON COLUMN work_order.qty           IS '수량(개)';
COMMENT ON COLUMN work_order.planned_start IS '계획 시작 (공장 시각)';
COMMENT ON COLUMN work_order.planned_end   IS '계획 종료 (공장 시각)';
COMMENT ON COLUMN work_order.created_ts    IS '만든 시각 (공장 시각)';
COMMENT ON COLUMN work_order.dispatched_ts IS '설비에 하달한 시각 (공장 시각). NULL이면 아직 못 보냄';

CREATE TABLE sim_truth (
    ts    timestamptz NOT NULL,
    kind  text        NOT NULL,
    data  jsonb       NOT NULL DEFAULT '{}'
);
CREATE INDEX sim_truth_kind_ts ON sim_truth (kind, ts);
COMMENT ON TABLE  sim_truth      IS '시뮬레이터 정답 기록. 예지보전 모델은 보지 않고 평가할 때만 쓴다';
COMMENT ON COLUMN sim_truth.ts   IS '공장 시각';
COMMENT ON COLUMN sim_truth.kind IS 'defect(불량 발생과 원인) | tool_over_limit(공구가 한계를 넘음)';
COMMENT ON COLUMN sim_truth.data IS 'defect: {machine, lot_id, piece, cause: base|tool_wear}, tool_over_limit: {machine, wear, life}';
