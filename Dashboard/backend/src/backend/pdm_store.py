"""예지보전 점수(ml.model.Score)를 pdm_score 표 한 줄로 바꾼다. history 단계와 실시간 점수 계산이 같이 쓴다."""
from __future__ import annotations

import json

SCORE_COLUMNS = ("ts, machine_id, score, level, alarm, baseline_alarm, cause, rul_run_h, rul_cal_h, top_metric, "
                 "top_resid, top_thr, slope6, product, ratios")


def score_row(cfg, model, sc) -> tuple:
    top = sc.top
    thr = model.thr.get(sc.machine, {}).get(top) if top else None
    return (cfg.factory_time(sc.t_end), sc.machine, round(sc.score, 4), sc.level, sc.alarm, sc.baseline_alarm,
            sc.cause, _r(sc.rul_run_h), _r(sc.rul_cal_h), top, _r(sc.resid.get(top) if top else None, 4),
            _r(thr, 4), _r(sc.slope6, 4), sc.product, json.dumps({k: round(v, 3) for k, v in sc.ratio.items()}))


def _r(v, n=2):
    return None if v is None else round(float(v), n)
