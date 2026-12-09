"""창고 현황 API(결정 0028): 자재창고·제품창고의 랙 번지별 팔레트와 최근 입·출고 기록. 보이기만 한다(공장에 영향 없음)."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from . import warehouse as wh
from .mes_api import _local, _tz, get_cfg, get_repo

router = APIRouter(prefix="/api")
LAG = timedelta(minutes=2)   # 수집기는 토픽마다 따로 쓴다: 공장 시각보다 2분 앞까지만 읽어야 빠진 기록이 없다(트윈과 같은 이유)


class WarehouseView:
    """창고 장부를 메모리에 두고, 부를 때마다 지난번 뒤에 생긴 기록만 더한다. 공장을 처음부터 다시 켜면(시각이 뒤로 가면) 새로 만든다."""

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.lock = threading.Lock()
        self.ledger = wh.Ledger(wh.racks_from(cfg.raw))
        self.upto: datetime | None = None

    def update(self, repo) -> datetime | None:
        clk = repo.clock()
        if clk is None:
            return self.upto
        upto = clk[0] - LAG
        if self.upto is not None and upto < self.upto:
            self.ledger, self.upto = wh.Ledger(wh.racks_from(self.cfg.raw)), None
        if self.upto is None or upto > self.upto:
            for e in repo.warehouse_events(self.upto, upto):
                self.ledger.apply(e)
            self.upto = upto
        return self.upto


def get_view(request: Request) -> WarehouseView:
    st = request.app.state
    if not hasattr(st, "warehouse"):
        st.warehouse = WarehouseView(st.cfg)
    return st.warehouse


@router.get("/warehouse")
def warehouse(request: Request, moves: int = Query(60, ge=0, le=300), r=Depends(get_repo), cfg=Depends(get_cfg),
              view: WarehouseView = Depends(get_view)):
    tz = _tz(request)
    with view.lock:
        upto = view.update(r)
        if upto is None:
            raise HTTPException(503, "시뮬레이터가 아직 공장 시각을 보내지 않았습니다")
        L = view.ledger
        pallets = [{"id": p.id, "wh": p.wh, "item": p.item, "qty": p.qty, "loc": p.loc, "since": _local(p.since, tz),
                    "order_id": p.order_id} for p in sorted(L.pallets.values(), key=lambda p: p.loc)]
        mv = [{"seq": m.seq, "ts": _local(m.ts, tz), "kind": m.kind, "item": m.item, "qty": m.qty, "pallet": m.pallet,
               "from": m.frm, "to": m.to, "ref": m.ref, "note": m.note} for m in L.moves[-moves:]] if moves else []
        summary = L.summary()
    return {"ts": _local(upto, tz),
            "racks": [{"id": x.id, "wh": x.wh, "item": x.item, "bays": x.bays, "levels": x.levels} for x in L.racks],
            "pallets": pallets, "moves": mv, "summary": summary, "reserved": r.reserved_stock()}
