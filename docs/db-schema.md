# DB 스키마

DB: TimescaleDB(PostgreSQL). 만드는 SQL은 [Dashboard/db/init.sql](../Dashboard/db/init.sql). 시각은 모두 공장 시각이다.
표를 바꾸면 기존 DB에는 반영되지 않는다. 개발 중에는 `docker compose down -v`로 지우고 다시 띄운다.

진행률·실적·LOT 추적은 따로 적어 두지 않고 `machine_event`에서 계산한다. 같은 사실을 두 곳에 적어 어긋나는 일을 막기 위해서다.

## sensor_reading
설비 센서 값. 가공 중에 공장 시간 1분마다 1건. 검사기 Q-01의 `diameter`는 검사한 제품마다 1건. 하이퍼테이블(7일 단위).

| 열 | 형 | 설명 |
|---|---|---|
| ts | timestamptz | 공장 시각 |
| machine_id | text | 설비 ID (L-01, L-02, M-01, M-02, G-01, Q-01) |
| metric | text | 센서 이름 (vibration_rms, spindle_current, spindle_temp, current, coolant_temp, diameter) |
| value | double | 센서 값. 단위는 `Dashboard/config/factory.yaml`의 `sensor_profiles` |

## machine_event
설비 이벤트.

| 열 | 형 | 설명 |
|---|---|---|
| ts | timestamptz | 공장 시각 |
| machine_id | text | 설비 ID |
| event_type | text | 아래 표 |
| event_id | text | 이벤트 고유 번호(시뮬레이터 실행 ID-순번). 같은 이벤트가 두 번 와도 한 번만 저장 |
| wo_id | text | 관련 작업지시 ID (없으면 NULL) |
| lot_id | text | 관련 제품 LOT ID (없으면 NULL) |
| data | jsonb | 이벤트 내용 |

| event_type | 뜻 | data |
|---|---|---|
| state | 설비 상태가 바뀜(상태가 같아도 작업지시가 바뀌면 다시 보냄) | `state`: RUN(가공), IDLE(대기), SETUP(셋업), MINOR_STOP(짧은 정지), TOOL_CHANGE(공구 교체), BREAKDOWN(고장 정지, 계획 외), HANDOVER(인수인계, 계획 정지), MAINT(계획 보전, 계획 정지), OFF(비근무). 작업 중이면 `wo_id`, 고장이면 `cause`, 계획 보전이면 `cause`에 보전 종류(bearing \| cooling) |
| wo_start | 작업지시 시작 | `wo_id`, `lot_id`, `seq`, `product` |
| wo_done | 작업지시 완료(LOT 전체가 그 공정을 마침) | `wo_id`, `lot_id`, `seq`, `qty` |
| part_done | 제품 한 개 가공 완료 | `wo_id`, `lot_id`, `piece`(LOT 안 번호), `product`, `cycle_min`. 검사(Q-01)면 `diameter`, `pass`도 |
| tool_change | 공구 교체 | `wear`(교체 전 마모량) |
| breakdown | 고장으로 멈춤 | `cause`: random(돌발) \| bearing(베어링 마모) \| cooling(냉각 이상) |
| repaired | 수리 끝 | `cause`, `repair_min`(수리에 걸린 분) |
| maintenance | 계획 보전 시작(지금 깎던 제품을 마친 뒤) | `kind`: bearing(베어링 교체) \| cooling(냉각 장치 정비) |
| maintained | 계획 보전 끝 | `kind`, `maint_min`(걸린 분) |

## customer_order
고객 주문(ERP). 매일 08:00~18:00 사이 주문마다 무작위 시각에 들어오는 주문(시드로 재현, 결정 0035), 제어 화면에서 추가한 주문. 결정 0014.

| 열 | 형 | 설명 |
|---|---|---|
| order_id | text | 주문 ID (ERP: O<날짜>-<번호>, 화면에서 추가: M<날짜>-<번호>) |
| customer | text | 고객 |
| product | text | 제품 코드 (A, B, C) |
| qty | integer | 주문 수량(개) |
| due_ts | timestamptz | 납기 |
| created_ts | timestamptz | 주문 시각 |
| source | text | 주문 출처: erp(매일 들어오는 주문) \| manual(제어 화면에서 추가) |
| allocated | integer | 완제품 여유 재고에서 끌어 쓴 수량 |
| shipped_ts | timestamptz | 출하 시각: 양품이 주문 수량만큼 모인 시각. NULL이면 아직 |

## purchase_order
환봉 발주. 입고되면 그 발주가 환봉 LOT이 된다. 재고 위치(재고 + 입고 예정 − 자재 대기)가 재주문점 아래로 떨어지면 발주한다.
환봉 재고는 따로 적지 않고 `입고된 발주 수량 합 − 내준 LOT 수량 합`으로 계산한다.

| 열 | 형 | 설명 |
|---|---|---|
| po_id | text | 발주 ID = 환봉 LOT 번호 (PO-<자재 코드>-<번호>, 처음 재고는 0000) |
| material | text | 환봉 종류 (`config`의 `materials`) |
| qty | integer | 수량(개). 제품 1개 = 환봉 1개 |
| ordered_ts | timestamptz | 발주 시각 |
| due_ts | timestamptz | 입고 예정 = 발주 시각 + 리드타임 |
| received_ts | timestamptz | 입고 시각. NULL이면 아직 |

## product_lot
제품 LOT: 만들 수량(주문 − 재고 사용 + 여유 수량 2%)을 최대 50개로 고르게 나눈 묶음. LOT 하나가 공정 4개를 함께 거친다.

| 열 | 형 | 설명 |
|---|---|---|
| lot_id | text | 제품 LOT ID (주문 LOT: <주문 ID>-L<번호>, 보충 LOT: <주문 ID>-R<번호>) |
| order_id | text | 어느 주문의 LOT인지 |
| product | text | 제품 코드 |
| qty | integer | LOT 수량(개). 여유 수량 포함 |
| material_lot | text | 쓴 환봉 LOT 번호(발주 ID, 먼저 들어온 것부터). 자재를 내주기 전에는 NULL |
| created_ts | timestamptz | 만든 시각 |
| kind | text | order(주문 LOT) \| makeup(불량으로 모자란 수량을 채우는 보충 LOT) |
| material | text | 환봉 종류 |
| issued_ts | timestamptz | 자재를 내주고 작업지시를 만든 시각. NULL이면 자재 대기 |

## work_order
작업지시: 제품 LOT 하나의 공정 하나를 설비 하나에서 한다. 진행 상황은 `machine_event`에서 계산한다.

| 열 | 형 | 설명 |
|---|---|---|
| wo_id | text | 작업지시 ID (<LOT ID>-<공정 순번>) |
| lot_id | text | 제품 LOT |
| seq | integer | 공정 순번 (1 선반, 2 밀링, 3 연마, 4 검사) |
| process | text | 공정 이름 |
| machine_id | text | 배정한 설비. 아직 하달하지 않았으면 재스케줄 때 바뀔 수 있다 |
| product | text | 제품 코드 |
| qty | integer | 수량(개) |
| planned_start | timestamptz | 계획 시작(셋업 시작). 하달 전이면 재스케줄 때 바뀐다 |
| planned_end | timestamptz | 계획 종료 |
| created_ts | timestamptz | 만든 시각 |
| dispatched_ts | timestamptz | 설비에 하달한 시각. NULL이면 아직 안 보냄. 5일차부터 MES가 쥐고 있다가 설비마다 "보냈지만 시작 안 한 작업"이 `scheduling.dispatch_ahead`개보다 적을 때 계획 순서대로 하나씩 보낸다 |

## sim_truth
시뮬레이터 정답 기록. 예지보전 모델은 보지 않고 평가할 때만 쓴다.

| 열 | 형 | 설명 |
|---|---|---|
| ts | timestamptz | 공장 시각 |
| kind | text | 아래 표 |
| data | jsonb | 아래 표 |

| kind | 뜻 | data |
|---|---|---|
| defect | 불량 발생과 원인 | `{machine, lot_id, piece, cause: base\|tool_wear\|cooling}` |
| tool_over_limit | 공구가 한계를 넘음 | `{machine, wear, life}` |
| bearing_installed | 새 베어링을 달았고 그 수명 | `{machine, life_hours}` (가공 시간 기준) |
| cooling_onset | 냉각 이상이 시작됨 | `{machine, rise_hours, injected}` |
| breakdown | 고장과 실제 수리 시간 | `{machine, cause, repair_min}` |
| inject | 제어 화면에서 넣은 고장·조짐 | `{machine, kind: breakdown\|bearing\|cooling}` |
| maintenance | 계획 보전 시작과 그때 남아 있던 실제 수명 | `{machine, kind, remaining_hours}` |

## pdm_score
예지보전 점수(4일차). 설비마다 가공 1시간(가공 중 1분 값 60개)마다 1줄. 과거 기간은 history 단계가, 그 뒤는 backend가 넣는다. 정답 표(sim_truth)는 쓰지 않은 모델의 결과다. 열 설명은 init.sql의 COMMENT.

| 열 | 설명 |
|---|---|
| ts, machine_id | 그 1시간의 마지막 센서 값 시각, 설비 ID (기본 키) |
| score | 이상 점수 = 잔차 ÷ 주의 기준(센서 중 가장 큰 값) |
| level | 0 정상 \| 1 주의 \| 2 경고(보전 권고) |
| alarm, baseline_alarm | 주의 조건을 채웠는지, 비교 기준(단순 임계값) 알람 |
| cause, rul_run_h, rul_cal_h | RUL 대상 고장, 남은 가공 시간, 공장 시간 환산 |
| top_metric, top_resid, top_thr, slope6, product | 근거: 가장 벗어난 센서, 잔차, 주의 기준, 최근 6시간 변화, 제품 |
| ratios | 센서별 잔차 ÷ 주의 기준 |

## schedule_run
재스케줄 기록(5일차). 새 LOT, 고장, 계획 보전 시작, 사용자 요청이 있을 때 아직 하달하지 않은 작업지시를 다시 계획할 때마다 1줄. 열 설명은 init.sql의 COMMENT.

| 열 | 설명 |
|---|---|
| run_id, ts | 번호, 다시 계획한 공장 시각 |
| trigger | 이유(쉼표로 여러 개): new_lot \| breakdown:<설비> \| maintenance:<설비> \| user |
| method, status | cpsat \| edd, CP-SAT 결과(optimal \| feasible) 또는 edd |
| n_ops, tardy_min, setup_min, objective | 다시 계획한 작업지시 수, 예상 납기 지연 합(안전 여유 반영, 근무 분), 예상 셋업 합(분), 목표 값 |
| items | 계획 `[작업지시, 설비, LOT, 제품, 시작, 끝, 셋업 여부]` 목록 |

## 과거 데이터
docker compose의 `history` 단계가 DB가 비어 있을 때 한 번 만든다(MQTT 안 거침). 설정의 `history.days`일(240일)을 같은 시드로 메모리에서 돌려(배정은 `history.scheduling_method`, EDD) 위 표들에 한꺼번에 쓰고, 시뮬레이터 이어 돌리기 기록을 남긴다. 그래서 실시간은 과거의 끝(설정의 start_time)부터 이어진다.

## sim_clock
시뮬레이터의 현재 공장 시각. 한 줄만 있다.

| 열 | 형 | 설명 |
|---|---|---|
| factory_ts | timestamptz | 현재 공장 시각 |
| speed | double | 현재 배속 (현실 1초 = 공장 몇 분). 0이면 멈춤(멈춘 동안 1초마다 같은 공장 시각으로 갱신) |
| updated_at | timestamptz | 마지막 갱신 현실 시각 (시뮬레이터가 살아 있는지 판단용) |

## error_log
각 서비스의 경고·오류(WARNING 이상). 서비스 → MQTT `factory/<site>/sys/log` → 수집기가 쓴다(결정 0029). 설정 `errlog.keep_days`(30일)가 지난 줄은 수집기가 10분마다 지운다.

| 열 | 형 | 설명 |
|---|---|---|
| id | bigserial | 줄 번호 |
| real_ts | timestamptz | 현실 시각(서비스가 남긴 때) |
| factory_ts | timestamptz | 그때의 공장 시각(수집기가 받은 마지막 공장 시각, 시작 직후엔 DB의 sim_clock) |
| service | text | simulator, edge-gateway, collector, backend, history |
| level | text | WARNING, ERROR, CRITICAL |
| logger | text | 남긴 코드 위치 이름 |
| message | text | 내용(1000자까지) |
| detail | text | 예외 추적(Traceback) 끝부분, 없으면 빈 값 |
| repeat | int | 60초 안에 같은 내용이 더 난 횟수 |
