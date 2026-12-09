"""오류 기록 API(7일차, 결정 0029): 서비스들의 경고·오류를 최근 것부터. 화면은 제어 탭 "최근 오류·경고"."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from .mes_api import _local, _tz, get_repo

router = APIRouter(prefix="/api")


@router.get("/errors")
def errors(request: Request, limit: int = Query(200, ge=1, le=2000), service: str | None = None,
           level: str | None = Query(None, pattern="^(WARNING|ERROR|CRITICAL)$"), r=Depends(get_repo)):
    tz = _tz(request)
    rows = r.errors(limit, service, level)
    return {
        "counts_24h": [{"service": c["service"], "level": c["level"], "n": int(c["n"])} for c in r.error_counts(24)],
        "rows": [{**x, "factory_ts": _local(x["factory_ts"], tz), "real_ts": _local(x["real_ts"], tz)} for x in rows],
    }
