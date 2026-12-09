#!/usr/bin/env bash
# 복원 시험(결정 0030). 떠 있는 스택에서 돈다. 공장 데이터를 되돌리므로 점검용 프로젝트에서만 쓴다:
#   COMPOSE_PROJECT_NAME=sf-check bash Dashboard/backup/restore_test.sh
# 1) 공장을 멈추고 행 수·공장 시각을 적는다 2) 백업 3) 다시 흐르게 해 행을 늘린다
# 4) 그 백업으로 되돌린다 5) 행 수·공장 시각이 1)과 같은지 6) 다시 흐르게 해 공장 시각이 앞으로 가는지
set -euo pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
API=${API:-http://localhost:8080}
: "${COMPOSE_PROJECT_NAME:?점검용 프로젝트 이름(COMPOSE_PROJECT_NAME)을 주세요. 실제 공장 데이터를 되돌리지 않게}"

sql() { docker compose exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tA -c \"$1\""; }
snap() {
  sql "SELECT (SELECT count(*) FROM sensor_reading) || ' ' || (SELECT count(*) FROM machine_event) || ' ' ||
       (SELECT count(*) FROM product_lot) || ' ' || (SELECT count(*) FROM work_order) || ' ' ||
       (SELECT count(*) FROM customer_order) || ' ' || (SELECT factory_ts FROM sim_clock WHERE id = 1)"
}
pause() { curl -sf -X POST "$API/api/sim/pause" -H 'content-type: application/json' -d "{\"paused\": $1}" >/dev/null; }

pause true; sleep 5
A=$(snap); echo "1) 멈춤: 센서 이벤트 LOT 작업지시 주문 공장시각 = $A"
docker compose run --rm --no-deps backup now
NAME=$(docker compose run --rm --no-deps backup list | tail -1 | cut -d' ' -f1)
echo "2) 백업: $NAME"
pause false; sleep 30
B=$(snap); echo "3) 30초 흐른 뒤 = $B"
[ "$A" != "$B" ] || { echo "실패: 다시 흐르게 했는데 행이 안 늘었다"; exit 1; }
t0=$(date +%s)
bash Dashboard/backup/restore.sh "$NAME"
echo "4) 되돌리기 $(( $(date +%s) - t0 ))초"
sleep 5
C=$(snap); echo "5) 되돌린 뒤 = $C"
[ "$A" = "$C" ] || { echo "실패: 되돌린 뒤 행 수·공장 시각이 백업 때와 다르다"; exit 1; }
pause false; sleep 20
D=$(snap); echo "6) 다시 흐른 뒤 = $D"
[ "$(echo "$D" | cut -d' ' -f6-)" \> "$(echo "$A" | cut -d' ' -f6-)" ] || { echo "실패: 공장 시각이 앞으로 가지 않는다"; exit 1; }
docker compose logs --since "$t0" simulator | grep -q "이어 돌리기" || { echo "실패: 시뮬레이터가 이어 돌리지 않았다"; exit 1; }
echo "통과: 백업 때 상태로 되돌아가고 거기서 이어 돈다"
