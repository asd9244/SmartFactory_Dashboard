"""6일차 결정 0025 근거: 같은 조건(현재 조건)을 시드만 바꿔 트윈을 3일 돌리면 결과가 얼마나 흔들리나.
시작점은 과거 데이터 생성(EDD)으로 10일 돌린 공장. 결과: docs/eval/6일차-트윈-OPC-UA-근거.md
실행(Dashboard/에서): uv run --package backend python scripts/day6_twin_seed_noise.py"""

import json
import sys

sys.path.insert(0, "backend/tests")
from test_twin import rows_from
from backend import twin
from backend.history import simulate
from simulator import config

CFG = config.load()
cfg_e = config.parse(
    {**CFG.raw, "scheduling": {**CFG.raw["scheduling"], "method": "edd"}}
)
run = simulate(cfg_e, 10, tick_min=10)
st = twin.TwinState(
    snap=json.loads(json.dumps(run.factory.snapshot())), rows=rows_from(run.repo)
)
for seed in (42, 43, 44, 45, 46):
    c = config.parse({**CFG.raw, "seed": seed})
    r = twin.run_condition(c, st, None, 3)
    print(seed, r["good"], r["shipped_orders"], round(r["oee_avg"], 3), r["breakdowns"])
