"""6일차 결정 0025 근거: 실제 공장에서 트윈 상태 복사(시뮬레이터 요약 + DB 읽기)에 걸리는 시간.
공장이 떠 있어야 한다(API 8000). 1일 EDD 실험을 하나 돌린다. 결과: docs/eval/6일차-트윈-OPC-UA-근거.md
실행: uv run --no-project python scripts/day6_twin_capture_time.py"""

import json
import time
import urllib.request

B = "http://localhost:8000"


def get(p):
    with urllib.request.urlopen(B + p, timeout=30) as r:
        return json.loads(r.read())


req = urllib.request.Request(
    B + "/api/twin/runs",
    json.dumps({"condition": "order_edd", "days": 1}).encode(),
    {"Content-Type": "application/json"},
)
t0 = time.monotonic()
urllib.request.urlopen(req).read()
cap = None
while True:
    j = get("/api/twin/runs/latest")
    if cap is None and j["status"] in ("running", "done", "error"):
        cap = time.monotonic() - t0
    if j["status"] in ("done", "error"):
        break
    time.sleep(0.05)
print(
    f"상태 복사 {cap:.2f}초, 1일 실험 전체 {time.monotonic() - t0:.1f}초, {j['status']}, {j['error']}, 출하 {j['baseline']['shipped_orders']}/{j['variant']['shipped_orders']}, 준수율 {j['baseline']['on_time_rate']}/{j['variant']['on_time_rate']}"
)
