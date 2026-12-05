# DB 스키마

DB: TimescaleDB(PostgreSQL). 만드는 SQL은 [Dashboard/db/init.sql](../Dashboard/db/init.sql). 시각은 모두 공장 시각이다.

## sensor_reading
설비 센서 요약값. 가동 중에 공장 시간 1분마다 1건. 하이퍼테이블(7일 단위로 나눠 저장).

| 열 | 형 | 설명 |
|---|---|---|
| ts | timestamptz | 공장 시각 |
| machine_id | text | 설비 ID (예: L-01) |
| metric | text | 센서 이름 (vibration_rms, spindle_current, spindle_temp 등) |
| value | double | 센서 값. 단위는 `Dashboard/config/factory.yaml`의 `sensors.unit` |

## machine_event
설비 이벤트: 상태 변화, 가공 완료 등.

| 열 | 형 | 설명 |
|---|---|---|
| ts | timestamptz | 공장 시각 |
| machine_id | text | 설비 ID |
| event_type | text | `state`(상태 변화) 또는 `part_done`(가공 완료) |
| data | jsonb | state: `{"state": "RUN"(가동)/"IDLE"(대기)/"HANDOVER"(교대 인수인계 정지)/"OFF"(비근무)}`, part_done: `{"product", "count"}` |

## sim_clock
시뮬레이터의 현재 공장 시각. 한 줄만 있다.

| 열 | 형 | 설명 |
|---|---|---|
| factory_ts | timestamptz | 현재 공장 시각 |
| speed | double | 현재 배속 (현실 1초 = 공장 몇 분) |
| updated_at | timestamptz | 마지막 갱신 현실 시각 (시뮬레이터가 살아 있는지 판단용) |
