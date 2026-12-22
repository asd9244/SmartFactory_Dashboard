---
name: check-done
description: 완료 점검. CLAUDE.md의 완료 기준(동작 + 테스트 + 깨끗한 상태에서 docker compose up 한 번 + 기록)을 정해진 순서로 점검하고 표로 보고한다. 인자로 날 번호(예 2)를 주면 명세 8절의 그날 목표도 함께 점검한다.
disable-model-invocation: true
argument-hint: "[날 번호]"
---

# 완료 점검

CLAUDE.md의 완료 기준을 점검한다. 넷 중 하나라도 빠지면 "완료 아님"이다.
보고는 한국어로 한다. 점검 중 실패를 발견해도 고치지 않는다. 결과와 원인만 보고하고, 고칠지는 사용자에게 묻는다.

이 문서에는 서비스 이름, 표 이름, 테스트 폴더를 적지 않는다. 매번 저장소에서 읽어 온다. 그래서 구성이 바뀌어도 이 문서를 고칠 일이 적다.
점검 방법 자체가 바뀌어야 하면(예: 포트 변경, 새 종류의 서비스) 이 문서를 고친다.

## 0. 시작 전 알림
- 사용자에게 한 줄로 알린다: "지금 돌고 있는 공장을 잠시 멈추고, 새로 받은 저장소로 처음부터 띄워 봅니다. 몇 분 걸립니다."
- `git status --short`를 보고 커밋하지 않은 변경이 있으면 목록을 보여 준다. 새로 받은 저장소에는 커밋된 것만 들어가므로, 이 변경은 점검에 포함되지 않는다고 알린다.
- 지금 돌고 있는 서비스를 기록해 둔다: 저장소 맨 위에서 `docker compose ps --services --status running`. 끝나고 다시 띄울 때 쓴다.

## 1. 테스트
- `Dashboard/`에서 `uv run pytest -q -rs`를 실행한다. 테스트 폴더를 따로 적지 않고 전부 돌린다.
  - DB 통합 테스트는 `TEST_DATABASE_URL`이 있을 때만 돈다. 0단계에서 db 서비스가 돌고 있었으면 `TEST_DATABASE_URL=postgresql://factory:factory@localhost:5432/postgres`를 붙여 실행한다. 테스트는 같은 서버에 시험용 DB(`factory_test`)를 따로 만들고 지우므로 공장 데이터는 건드리지 않는다.
  - db가 꺼져 있었으면 그냥 실행하고, 건너뛴 테스트 수와 이유(`-rs` 출력)를 보고에 적는다.
- 린트: `Dashboard/`에서 `uv run ruff check .`가 0건인지 본다(CI와 같은 검사, 결정 0031).
- 화면 코드는 `Dashboard/frontend/`에서 `npm ci` 뒤 `npm run build`로 타입 검사와 빌드를 확인한다.
- 통과 수, 실패 수, 경고 수를 기록한다.

## 2. 깨끗한 상태에서 docker compose up 한 번
깨끗한 상태 = 방금 받은 저장소. 지금 작업 폴더에 남은 파일(.env, 빌드 결과, DB 데이터)의 덕을 보지 않게 하려는 것이다.

1. 지금 공장을 멈춘다: 저장소 맨 위에서 `docker compose stop`. 데이터는 지우지 않는다(`down -v` 금지).
2. 임시 폴더에 새로 받는다: `git clone <저장소 맨 위 경로> <스크래치 폴더>/check-done`. 이미 있으면 지우고 받는다.
3. 받은 폴더에서 별도 프로젝트 이름으로 띄운다. 이름을 바꿔야 지금 공장의 DB 데이터와 섞이지 않는다.
   `docker compose -p sf-check up -d --build --wait --wait-timeout 300`
   - `.env`를 만들지 않는다. `.env` 없이 기본값으로 떠야 한다.
4. 상태를 확인한다.
   - `docker compose -p sf-check config --services`로 서비스 목록을 읽는다.
   - `docker compose -p sf-check ps -a`로 서비스마다 상태를 본다. 모두 running이어야 하고, healthcheck가 있으면 healthy여야 한다. 다시 시작한 횟수가 있으면 적는다.
   - 한 번 돌고 끝나는 단계(compose에서 `restart: "no"`인 서비스, 예: 과거 데이터 생성)는 running이 아니라 exited(0)이어야 한다. 로그 마지막 줄에 "완료"가 있는지 본다. 이 단계 때문에 처음 띄우는 데 몇 분 걸린다.
   - 1분쯤 기다린 뒤 `docker compose -p sf-check logs --no-color`에서 `error`, `Traceback`, `exception`을 찾아(대소문자 무시) 서비스별로 적는다.
5. 데이터가 끝까지 흐르는지 본다.
   - 볼 때만 흐름(결정 0034): `/api/clock`의 speed가 0인지(켤 때 멈춤) 본다. 그다음 멈춤 POST로 다시 흐르게 하고, 점검이 끝날 때까지 백그라운드로 30초마다 `POST /api/viewer/heartbeat`를 보낸다(안 보내면 5분 뒤 저절로 멈춰 아래 확인이 틀어진다).
   - backend: `/api/health`가 200인지. 그 밖의 GET API(backend 코드에서 목록을 읽는다)가 오류 없이 응답하는지. 필수 값(경로의 설비 ID, `metric` 같은 쿼리 값)은 코드와 다른 API 응답에서 읽어 채운다. 빠뜨리면 422가 나는데 그건 점검 실수다.
   - 화면: 화면 포트(docker-compose.yml에서 읽는다)의 첫 페이지가 200인지.
   - 실시간 연결: backend 코드에서 WebSocket 경로를 읽어, 화면 포트를 거쳐 붙는다. 3초 동안 메시지를 1개 이상 받는지 본다. 예: `node -e "const ws=new WebSocket('ws://localhost:<화면 포트><경로>');let n=0;ws.onmessage=()=>n++;setTimeout(()=>{console.log(n);process.exit(0)},3000)"`
   - 제어 명령: backend 코드에서 고장 넣기 POST를 찾아 설비 하나에 돌발 고장을 보낸다(점검용 프로젝트라 공장 데이터에 영향 없음). 2초 안에 설비 상태 API에서 그 설비가 고장 상태로 바뀌는지 본다. 수리가 공장 시간 1~3시간이라 오래 기다리면 이미 수리가 끝나 있다.
   - DB: `docker compose -p sf-check exec db psql -U factory -d factory -c "\dt"`로 표 목록을 읽는다. 행이 쌓여야 하는 표(센서, 이벤트처럼 시간이 붙은 표)는 30초 간격으로 행 수를 두 번 세서 늘어나는지 본다.
   - 작업지시 받음 확인(결정 0033): `SELECT count(*) FROM work_order WHERE dispatched_ts IS NOT NULL AND received_ts IS NULL`이 0이거나 방금 보낸 몇 건뿐인지(10초 뒤 다시 세어 0으로 돌아오는지) 본다. 시뮬레이터를 `restart`한 뒤에도 같은지 본다(재시작 사이 보낸 작업지시를 다시 보내 메운다). 과거 기간 작업지시는 `received_ts = dispatched_ts`여야 한다.
   - 재스케줄: 다시 계획 요청 POST(backend 코드에서 찾는다)를 보내고 2초 안에 스케줄 API의 가장 최근 재스케줄 이유가 사용자 요청으로 바뀌는지 본다.
   - 생산 흐름: `/api/flow`의 단계(stages) LOT 수 합이 요약의 진행 중 LOT 수와 같은지. 공정 하나(설정의 processes)로 `/api/flow/stage/<공정>`, 확인할 것 목록이나 주문 API에서 고른 주문 하나로 `/api/flow/orders/<주문 ID>`가 200인지 본다.
   - 예지보전: `/api/pdm`의 `enabled`가 true이고, 30초 뒤 DB에서 실시간 기간(설정의 start_time 이후) 점수 줄이 늘어나는지 본다.
   - 수집 경로(OPC UA, 6일차): 설정의 `opcua.enabled`가 true면 엣지 게이트웨이 로그에 "구독:" 줄이 있는지, 위 DB 확인에서 센서 행이 늘어나는지 본다. 게이트웨이를 `restart`하고 15초 뒤 센서 행이 다시 늘어나는지, 시뮬레이터 로그에 "응답이 2초 없음"(공장 시간 멈춤)과 "다시 붙음"이 있는지 본다(결정 0032). 그다음 `docker compose -p sf-check cp simulator:/state <임시 폴더>/state`로 기록을 복사해 `Dashboard/`에서 `uv run python scripts/backfill_lost_events.py <임시 폴더>/state postgresql://factory:factory@localhost:5432/factory`(확인만)를 돌려 "내용 다름 0, DB에만 있음 0, DB에 없음 0"인지 본다(잃은 사건이 없고, 다시 돌린 결과가 DB와 같다).
   - 디지털 트윈: `/api/twin/options`에서 조건 하나와 가장 짧은 기간을 골라 실험 시작 POST(backend 코드에서 찾는다)를 보내고, `/api/twin/runs/latest`가 2분 안에 `done`이 되며 현재 조건·바꾼 조건 결과가 둘 다 있는지 본다. 끝나면 `/api/twin/runs/latest/replay`가 200이고 두 조건 모두 `lots`·`states`가 비어 있지 않은지 본다(배치도 재생 자료, 결정 0027). `error`면 그 내용을 적는다.
   - 창고 현황(결정 0028): `/api/warehouse`가 200이고 `racks`가 설정 `warehouse`의 랙 수와 같은지, 자재 팔레트 수량 합이 `/api/stock`의 자재 재고와 같은지 본다. 30초 뒤 다시 읽어 `moves`의 마지막 `seq`가 늘었는지 본다.
   - 오류 기록(결정 0029): `/api/errors`가 200인지. 엣지 게이트웨이를 `restart`한 뒤(수집 경로 확인과 같이 해도 된다) 20초 안에 `service`가 `edge-gateway`인 줄이 새로 생기고 `factory_ts`가 비어 있지 않은지 본다. `docker inspect`로 서비스 하나의 로그 설정이 `max-size` 10m인지 본다.
   - 백업(결정 0030): 백업 서비스가 떠 있고, 시작 뒤 1분 안에 임시 폴더의 `backups/`에 `backup-*` 폴더(`meta.json`·`db.dump`·`state.tar.gz`·`models.tar.gz`)가 생겼는지 본다. 그다음 임시 폴더에서 `COMPOSE_PROJECT_NAME=sf-check bash Dashboard/backup/restore_test.sh`가 "통과"로 끝나는지 본다(공장을 되돌리므로 반드시 점검용 프로젝트 이름을 준다). 걸린 초를 적는다.
   - 멈춤: 멈춤 POST(backend 코드에서 찾는다)로 멈추고 3초 간격으로 `/api/clock`을 두 번 읽어 speed가 0이고 공장 시각이 같은지, updated_at은 늘었는지 본다. 다시 흐르게 한 뒤 공장 시각이 늘어나는지 본다.
   - 이어 돌리기: `/api/clock`의 공장 시각을 적고 `docker compose -p sf-check restart simulator`. 20초 뒤 공장 시각이 적은 시각보다 뒤인지(시작 시각으로 돌아가지 않았는지), 시뮬레이터 로그에 "이어 돌리기"가 있는지 본다.
6. 정리한다.
   - `docker compose -p sf-check down -v`
   - 임시 폴더를 지운다.
   - 0단계에서 돌고 있던 서비스가 있었으면 저장소 맨 위에서 `docker compose up -d`로 다시 띄우고, 다시 떴는지 확인한다.

## 3. 그날 목표 (인자로 날 번호를 받았을 때만)
- `docs/dashboard-prompt.md` 8절 표에서 그날의 "끝나면 보이는 것"을 읽는다.
- 항목마다 2단계에서 직접 확인했으면 "확인함", 안 되면 "안 됨", 확인할 방법이 없었으면 "확인 안 함"이라고 적는다. 추측해서 "됨"이라고 쓰지 않는다.

## 4. 기록
- 마지막 점검 이후(모르면 오늘) 커밋에서 바뀐 `docs/decisions/`, `docs/troubleshooting/`, `docs/eval/` 파일을 `git log`로 찾는다.
- 결정 기록 중 "이유" 줄이 비었거나 초안 표시가 남은 것을 찾는다. 있으면 사용자에게 채팅으로 이유를 묻고, 답을 받아 Claude가 채운다. 사용자에게 파일을 직접 고치라고 하지 않는다.
- 오늘 대화에서 선택지가 둘 이상이었던 결정, 30분 넘게 막힌 문제, 성능·정확도 측정이 있었는데 기록이 없으면 빠진 것으로 적는다.
- 새 용어가 용어집.md에 들어갔는지 본다.

## 5. 보고
아래 표로 보고한다. 완료가 아니면 무엇이 빠졌는지 한 줄씩 적는다.

| 기준 | 결과 | 근거 |
|---|---|---|
| 동작 | 완료 / 완료 아님 | 데이터 흐름 확인 결과 |
| 테스트 | 완료 / 완료 아님 | 통과·실패 수 |
| 깨끗한 상태에서 docker compose up | 완료 / 완료 아님 | 서비스 상태, 로그 오류 |
| 기록 | 완료 / 완료 아님 / 해당 없음 | 빠진 기록 |
| CI | 통과 / 실패 / 확인 안 함 | push한 뒤 `https://api.github.com/repos/asd9244/SmartFactory_Dashboard/actions/runs?per_page=1`의 `status`·`conclusion`(끝날 때까지 몇 분 기다린다). 실패면 Actions 탭에서 실패한 단계를 읽는다 |

그 뒤에 덧붙인다.
- 그날 목표 점검 결과 (3단계를 했을 때)
- 사용자가 직접 확인하는 방법: 어느 화면(주소)에서 무엇을 보면 되는지
- 넷 다 완료이고 커밋하지 않은 변경이 없으면 그렇다고 알린다. 커밋하지 않은 변경이 있으면 커밋할지 묻는다.
