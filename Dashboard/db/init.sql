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
COMMENT ON TABLE  machine_event            IS '설비 이벤트: 상태 변화, 작업지시 시작·완료, 가공 완료, 공구 교체, 고장·수리';
COMMENT ON COLUMN machine_event.ts         IS '공장 시각';
COMMENT ON COLUMN machine_event.machine_id IS '설비 ID';
COMMENT ON COLUMN machine_event.event_type IS 'state | wo_start | wo_done | part_done | tool_change | breakdown | repaired';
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
COMMENT ON COLUMN sim_clock.speed      IS '현재 배속 (현실 1초 = 공장 몇 분). 0이면 멈춤';
COMMENT ON COLUMN sim_clock.updated_at IS '마지막 갱신 현실 시각 (시뮬레이터가 살아 있는지 판단용)';

CREATE TABLE customer_order (
    order_id    text        PRIMARY KEY,
    customer    text        NOT NULL,
    product     text        NOT NULL,
    qty         integer     NOT NULL CHECK (qty > 0),
    due_ts      timestamptz NOT NULL,
    created_ts  timestamptz NOT NULL,
    source      text        NOT NULL DEFAULT 'erp',
    allocated   integer     NOT NULL DEFAULT 0 CHECK (allocated >= 0),
    shipped_ts  timestamptz
);
CREATE INDEX customer_order_open ON customer_order (created_ts) WHERE shipped_ts IS NULL;
COMMENT ON TABLE  customer_order            IS '고객 주문(ERP). 매일 08:00 무작위 주문, 제어 화면에서 추가한 주문';
COMMENT ON COLUMN customer_order.order_id   IS '주문 ID (ERP: O<날짜>-<번호>, 화면에서 추가: M<날짜>-<번호>)';
COMMENT ON COLUMN customer_order.customer   IS '고객';
COMMENT ON COLUMN customer_order.product    IS '제품 코드 (A, B, C)';
COMMENT ON COLUMN customer_order.qty        IS '주문 수량(개)';
COMMENT ON COLUMN customer_order.due_ts     IS '납기 (공장 시각)';
COMMENT ON COLUMN customer_order.created_ts IS '주문 시각 (공장 시각)';
COMMENT ON COLUMN customer_order.source     IS '주문 출처: erp(매일 들어오는 주문) | manual(제어 화면에서 추가)';
COMMENT ON COLUMN customer_order.allocated  IS '완제품 재고(여유 재고)에서 끌어 쓴 수량';
COMMENT ON COLUMN customer_order.shipped_ts IS '출하 시각: 양품이 주문 수량만큼 모인 시각(공장 시각). NULL이면 아직';

CREATE TABLE purchase_order (
    po_id       text        PRIMARY KEY,
    material    text        NOT NULL,
    qty         integer     NOT NULL CHECK (qty > 0),
    ordered_ts  timestamptz NOT NULL,
    due_ts      timestamptz NOT NULL,
    received_ts timestamptz
);
COMMENT ON TABLE  purchase_order             IS '환봉 발주. 입고되면 그 발주가 환봉 LOT이 된다';
COMMENT ON COLUMN purchase_order.po_id       IS '발주 ID = 환봉 LOT 번호 (PO-<자재 코드>-<번호>, 처음 재고는 번호 0000)';
COMMENT ON COLUMN purchase_order.material    IS '환봉 종류 (config의 materials)';
COMMENT ON COLUMN purchase_order.qty         IS '수량(개). 제품 1개 = 환봉 1개';
COMMENT ON COLUMN purchase_order.ordered_ts  IS '발주 시각 (공장 시각)';
COMMENT ON COLUMN purchase_order.due_ts      IS '입고 예정 시각 = 발주 시각 + 리드타임';
COMMENT ON COLUMN purchase_order.received_ts IS '입고 시각. NULL이면 아직 안 들어옴';

CREATE TABLE product_lot (
    lot_id       text        PRIMARY KEY,
    order_id     text        NOT NULL REFERENCES customer_order,
    product      text        NOT NULL,
    qty          integer     NOT NULL CHECK (qty > 0),
    material_lot text,
    created_ts   timestamptz NOT NULL,
    kind         text        NOT NULL DEFAULT 'order',
    material     text        NOT NULL,
    issued_ts    timestamptz
);
CREATE INDEX product_lot_waiting ON product_lot (created_ts) WHERE issued_ts IS NULL;
COMMENT ON TABLE  product_lot              IS '제품 LOT: 만들 수량을 최대 50개로 나눈 묶음. LOT 하나가 공정 4개를 함께 거친다';
COMMENT ON COLUMN product_lot.lot_id       IS '제품 LOT ID (주문 LOT: <주문 ID>-L<번호>, 보충 LOT: <주문 ID>-R<번호>)';
COMMENT ON COLUMN product_lot.order_id     IS '어느 주문의 LOT인지';
COMMENT ON COLUMN product_lot.product      IS '제품 코드';
COMMENT ON COLUMN product_lot.qty          IS 'LOT 수량(개). 여유 수량 포함';
COMMENT ON COLUMN product_lot.material_lot IS '쓴 환봉 LOT 번호(발주 ID, 먼저 들어온 것부터). 자재를 내주기 전에는 NULL';
COMMENT ON COLUMN product_lot.created_ts   IS '만든 시각 (공장 시각)';
COMMENT ON COLUMN product_lot.kind         IS 'order(주문 LOT) | makeup(불량으로 모자란 수량을 채우는 보충 LOT)';
COMMENT ON COLUMN product_lot.material     IS '환봉 종류';
COMMENT ON COLUMN product_lot.issued_ts    IS '자재를 내주고 작업지시를 만든 시각. NULL이면 자재 대기';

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
    received_ts   timestamptz,
    UNIQUE (lot_id, seq)
);
CREATE INDEX work_order_machine ON work_order (machine_id, planned_end DESC);
CREATE INDEX work_order_undispatched ON work_order (created_ts) WHERE dispatched_ts IS NULL;
CREATE INDEX work_order_unreceived ON work_order (dispatched_ts) WHERE dispatched_ts IS NOT NULL AND received_ts IS NULL;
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
COMMENT ON COLUMN work_order.received_ts   IS '시뮬레이터가 받았다고 알려 온 시각 (공장 시각). 하달했는데 NULL이면 MES가 다시 보낸다(결정 0033)';

CREATE TABLE sim_truth (
    ts    timestamptz NOT NULL,
    kind  text        NOT NULL,
    data  jsonb       NOT NULL DEFAULT '{}'
);
CREATE INDEX sim_truth_kind_ts ON sim_truth (kind, ts);
COMMENT ON TABLE  sim_truth      IS '시뮬레이터 정답 기록. 예지보전 모델은 보지 않고 평가할 때만 쓴다';
COMMENT ON COLUMN sim_truth.ts   IS '공장 시각';
COMMENT ON COLUMN sim_truth.kind IS 'defect | tool_over_limit | bearing_installed | cooling_onset | breakdown | inject. docs/db-schema.md 참고';
COMMENT ON COLUMN sim_truth.data IS '정답 내용. docs/db-schema.md 참고';

-- 4일차: 예지보전 점수. 설비마다 가공 1시간마다 1줄(backend가 실시간으로, history 단계가 과거 기간을 넣는다)
CREATE TABLE pdm_score (
    ts          timestamptz      NOT NULL,
    machine_id  text             NOT NULL,
    score       double precision NOT NULL,
    level       smallint         NOT NULL,
    alarm       boolean          NOT NULL,
    baseline_alarm boolean       NOT NULL,
    cause       text,
    rul_run_h   double precision,
    rul_cal_h   double precision,
    top_metric  text,
    top_resid   double precision,
    top_thr     double precision,
    slope6      double precision,
    product     text,
    ratios      jsonb            NOT NULL DEFAULT '{}',
    PRIMARY KEY (machine_id, ts)
);
COMMENT ON TABLE  pdm_score                IS '예지보전 점수: 설비마다 가공 1시간(가공 중 1분 요약값 60개)마다 1줄. 정답 표는 쓰지 않은 모델의 결과';
COMMENT ON COLUMN pdm_score.ts             IS '그 1시간의 마지막 센서 값 시각(공장 시각)';
COMMENT ON COLUMN pdm_score.machine_id     IS '설비 ID';
COMMENT ON COLUMN pdm_score.score          IS '이상 점수 = 잔차 / 주의 기준 (센서 중 가장 큰 값). 1을 넘으면 주의 기준을 넘음';
COMMENT ON COLUMN pdm_score.level          IS '0 정상 | 1 주의(기준을 연속으로 넘음) | 2 경고(RUL이 경고 기준 이하, 보전 권고)';
COMMENT ON COLUMN pdm_score.alarm          IS '주의 조건(연속 규칙)을 채웠는지';
COMMENT ON COLUMN pdm_score.baseline_alarm IS '비교 기준(단순 임계값: 원값 고정 기준) 알람';
COMMENT ON COLUMN pdm_score.cause          IS 'RUL 대상 고장(bearing | cooling). 해당 고장이 없는 설비는 NULL';
COMMENT ON COLUMN pdm_score.rul_run_h      IS '고장까지 남은 가공 시간 예측(h). 대표 센서가 조짐 기준 아래면 NULL';
COMMENT ON COLUMN pdm_score.rul_cal_h      IS '공장 시간으로 환산한 RUL(h) = 가공 시간 RUL / 최근 24시간 가공 비율';
COMMENT ON COLUMN pdm_score.top_metric     IS '근거: 가장 벗어난 센서';
COMMENT ON COLUMN pdm_score.top_resid      IS '근거: 그 센서의 잔차(평소 값보다 얼마나 높은지, 센서 단위)';
COMMENT ON COLUMN pdm_score.top_thr        IS '근거: 그 센서의 주의 기준(잔차, 센서 단위)';
COMMENT ON COLUMN pdm_score.slope6         IS '근거: 그 센서 잔차의 최근 6시간(가공) 변화';
COMMENT ON COLUMN pdm_score.product        IS '그 1시간에 가장 많이 깎은 제품';
COMMENT ON COLUMN pdm_score.ratios         IS '센서별 잔차 / 주의 기준';

CREATE TABLE schedule_run (
    run_id      bigserial        PRIMARY KEY,
    ts          timestamptz      NOT NULL,
    trigger     text             NOT NULL,
    method      text             NOT NULL,
    status      text             NOT NULL,
    n_ops       integer          NOT NULL,
    tardy_min   double precision NOT NULL,
    setup_min   double precision NOT NULL,
    objective   double precision NOT NULL,
    items       jsonb            NOT NULL
);
COMMENT ON TABLE  schedule_run           IS '재스케줄 기록(5일차): 아직 설비에 보내지 않은 작업지시를 다시 계획할 때마다 1줄';
COMMENT ON COLUMN schedule_run.ts        IS '다시 계획한 공장 시각';
COMMENT ON COLUMN schedule_run.trigger   IS '이유(쉼표로 여러 개): new_lot | breakdown:<설비> | maintenance:<설비> | user';
COMMENT ON COLUMN schedule_run.method    IS 'cpsat | edd';
COMMENT ON COLUMN schedule_run.status    IS 'CP-SAT 결과(optimal | feasible) 또는 edd';
COMMENT ON COLUMN schedule_run.n_ops     IS '다시 계획한 작업지시 수';
COMMENT ON COLUMN schedule_run.tardy_min IS '이 계획의 예상 납기 지연 합(LOT별, 근무 분)';
COMMENT ON COLUMN schedule_run.setup_min IS '이 계획의 예상 셋업 시간 합(분)';
COMMENT ON COLUMN schedule_run.objective IS '목표 값 = 지연 x 지연 무게 + 셋업 x 셋업 무게 + 완료 시각 x 작은 무게(설정 scheduling.weights)';
COMMENT ON COLUMN schedule_run.items     IS '계획: [작업지시, 설비, LOT, 제품, 시작, 끝, 셋업 여부] 목록(시작 순)';
CREATE INDEX schedule_run_ts ON schedule_run (ts DESC);

-- 오류 기록(7일차, 결정 0029): 서비스의 경고·오류. 수집기도 시작할 때 없으면 만든다(이미 쓰던 DB)
CREATE TABLE error_log (
    id         bigserial PRIMARY KEY,
    factory_ts timestamptz,            -- 수집기가 받았을 때의 공장 시각(공장 시각을 아직 모르면 비어 있음)
    real_ts    timestamptz NOT NULL,   -- 로그가 난 현실 시각
    service    text NOT NULL,          -- simulator, collector, backend, edge-gateway, history
    level      text NOT NULL,          -- WARNING, ERROR, CRITICAL
    logger     text NOT NULL,          -- 로그를 낸 곳(파이썬 로거 이름)
    message    text NOT NULL,
    detail     text,                   -- 예외면 Traceback(뒤 4000자)
    repeat     int NOT NULL DEFAULT 0  -- 이 기록 전에 같은 곳 같은 문장을 참은 수
);
CREATE INDEX error_log_real_ts ON error_log (real_ts DESC);
