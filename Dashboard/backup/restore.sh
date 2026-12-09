#!/usr/bin/env bash
# 백업으로 되돌린다(결정 0030). 저장소 어디서든: bash Dashboard/backup/restore.sh [백업 이름]
# 이름이 없으면 가장 최근 것. 목록: docker compose run --rm --no-deps backup list
# 순서: DB를 쓰는 서비스를 멈춤 -> 지금 상태를 먼저 백업 -> DB·이어 돌리기 기록·모델을 되돌림 -> 다시 띄움
set -euo pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1   # Windows Git Bash가 컨테이너 안 경로(/app)를 바꾸지 않게
docker compose stop frontend backend edge-gateway simulator collector backup
docker compose up -d --wait db
docker compose run --rm --no-deps backup restore "$@"
docker compose up -d --wait
echo "되돌렸습니다. 화면: http://localhost:8080"
