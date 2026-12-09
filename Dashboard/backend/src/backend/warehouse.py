"""창고 현황(결정 0028): 자재창고·제품창고의 랙 번지별 팔레트와 입·출고 기록.

공장 결과에는 영향이 없다(보이기만). 이미 DB에 있는 기록을 시각 순으로 다시 읽어 창고 장부를 만든다.

- 자재 입고: 발주가 입고되면 그 발주(환봉 LOT) 하나 = 팔레트 하나
- 자재 출고: 제품 LOT에 자재를 내주면(LOT 수량만큼 환봉) 먼저 들어온 팔레트부터 꺼낸다(선입선출, MES와 같은 순서)
- 제품 입고: 제품 LOT이 검사를 마치면 그 LOT의 양품 = 팔레트 하나
- 제품 출고: 주문이 출하되면 주문 수량만큼 꺼낸다. 그 주문의 팔레트 먼저, 모자라면 같은 제품의 여유 재고 팔레트(먼저 들어온 것부터).
  주문은 양품 수가 차는 순간 출하되므로 아직 검사 중인 LOT의 양품이 바로 나갈 수 있다(창고를 거치지 않음, "검사장에서 바로").
  그 LOT이 검사를 마치면 이미 나간 만큼 뺀 나머지만 팔레트가 된다. 출하 뒤 남은 팔레트는 여유 재고가 된다.

번지: <랙>-<칸 2자리>-<단>. 빈 번지 중 칸 번호가 작고, 같은 칸에서는 아래 단부터 채운다. 랙이 다 차면 바닥 임시 적치.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

MAT_IN, MAT_OUT, PROD_IN, PROD_OUT = "자재 입고", "자재 출고", "제품 입고", "제품 출고"
KIND_ORDER = {MAT_IN: 0, MAT_OUT: 1, PROD_IN: 2, PROD_OUT: 3}   # 같은 시각이면 이 순서로
FLOOR = "바닥"


@dataclass
class Pallet:
    id: str             # 자재: 발주 ID, 제품: 제품 LOT ID
    wh: str             # material | product
    item: str           # 자재 이름 또는 제품
    qty: int
    loc: str
    since: datetime
    order_id: str | None = None   # 제품: 이 주문의 출하 대기. None이면 여유 재고


@dataclass
class Move:
    ts: datetime
    kind: str
    item: str
    qty: int
    pallet: str
    frm: str            # 번지, 또는 입고장·생산라인·검사장·출하장
    to: str
    ref: str            # 발주·제품 LOT·주문 ID
    note: str = ""
    seq: int = 0        # 장부에 적힌 순번(화면이 새 기록만 움직이게)


@dataclass
class Rack:
    id: str
    wh: str
    item: str
    bays: int
    levels: int


def racks_from(cfg_raw: dict) -> list[Rack]:
    """설정 warehouse 절: 창고마다 품목별 랙(칸 수 x 단 수)."""
    w = cfg_raw.get("warehouse") or {}
    out = []
    for wh in ("material", "product"):
        s = w.get(wh) or {}
        for item, rid in (s.get("racks") or {}).items():
            out.append(Rack(rid, wh, str(item), int(s.get("bays", 6)), int(s.get("levels", 3))))
    return out


@dataclass
class Ledger:
    racks: list[Rack]
    pallets: dict[str, Pallet] = field(default_factory=dict)
    moves: list[Move] = field(default_factory=list)
    shipped_direct: dict[str, int] = field(default_factory=dict)   # 제품 LOT -> 검사장에서 바로 나간 양품 수
    keep_moves: int = 300
    _floor_n: int = 0
    _seq: int = 0
    applied: list[int] = field(default_factory=lambda: [0, 0, 0, 0])   # 종류(k)별로 적용한 기록 수

    # ---- 번지 ----
    def _free_loc(self, wh: str, item: str) -> str:
        used = {p.loc for p in self.pallets.values()}
        for r in self.racks:
            if r.wh == wh and r.item == item:
                for b in range(1, r.bays + 1):
                    for lv in range(1, r.levels + 1):
                        loc = f"{r.id}-{b:02d}-{lv}"
                        if loc not in used:
                            return loc
        self._floor_n += 1
        return f"{FLOOR}-{self._floor_n}"

    def _move(self, *a, **kw) -> None:
        self._seq += 1
        self.moves.append(Move(*a, **kw, seq=self._seq))
        if len(self.moves) > self.keep_moves:
            del self.moves[: len(self.moves) - self.keep_moves]

    # ---- 기록 적용(시각 순) ----
    def material_in(self, ts: datetime, po_id: str, material: str, qty: int) -> None:
        loc = self._free_loc("material", material)
        self.pallets[po_id] = Pallet(po_id, "material", material, qty, loc, ts)
        self._move(ts, MAT_IN, material, qty, po_id, "입고장", loc, po_id)

    def material_out(self, ts: datetime, lot_id: str, material: str, qty: int) -> None:
        need = qty
        for p in sorted((p for p in self.pallets.values() if p.wh == "material" and p.item == material),
                        key=lambda p: (p.since, p.id)):
            if need <= 0:
                break
            take = min(need, p.qty)
            p.qty -= take
            need -= take
            self._move(ts, MAT_OUT, material, take, p.id, p.loc, "생산라인", lot_id,
                       "팔레트 비움" if p.qty == 0 else "")
            if p.qty == 0:
                del self.pallets[p.id]
        if need > 0:   # 장부상 재고보다 많이 내줌(시작 재고 등): 기록만 남긴다
            self._move(ts, MAT_OUT, material, need, "", "?", "생산라인", lot_id, "창고 장부에 없는 수량")

    def product_in(self, ts: datetime, lot_id: str, product: str, good: int, order_id: str,
                   order_shipped: bool) -> None:
        qty = good - self.shipped_direct.pop(lot_id, 0)
        if qty <= 0:
            return
        loc = self._free_loc("product", product)
        self.pallets[lot_id] = Pallet(lot_id, "product", product, qty, loc, ts, None if order_shipped else order_id)
        self._move(ts, PROD_IN, product, qty, lot_id, "검사장", loc, lot_id,
                   "여유 재고" if order_shipped else "")

    def product_out(self, ts: datetime, order_id: str, product: str, qty: int,
                    open_lots: list[tuple[str, int]] = ()) -> None:
        """open_lots: 이 주문의 아직 검사 중인 LOT과 그 LOT에서 지금까지 나온 양품 수(검사장에서 바로 나가는 몫)."""
        need = qty
        mine = sorted((p for p in self.pallets.values() if p.wh == "product" and p.order_id == order_id),
                      key=lambda p: (p.since, p.id))
        free = sorted((p for p in self.pallets.values()
                       if p.wh == "product" and p.order_id is None and p.item == product), key=lambda p: (p.since, p.id))
        for p in mine + free:
            if need <= 0:
                break
            take = min(need, p.qty)
            p.qty -= take
            need -= take
            self._move(ts, PROD_OUT, product, take, p.id, p.loc, "출하장", order_id,
                       "" if p.order_id == order_id else "여유 재고에서")
            if p.qty == 0:
                del self.pallets[p.id]
        for lot_id, good_so_far in open_lots:
            if need <= 0:
                break
            take = min(need, good_so_far - self.shipped_direct.get(lot_id, 0))
            if take <= 0:
                continue
            self.shipped_direct[lot_id] = self.shipped_direct.get(lot_id, 0) + take
            need -= take
            self._move(ts, PROD_OUT, product, take, lot_id, "검사장", "출하장", order_id, "검사장에서 바로")
        for p in self.pallets.values():   # 출하 뒤 남은 이 주문의 팔레트는 여유 재고
            if p.order_id == order_id:
                p.order_id = None

    def apply(self, e: dict) -> None:
        """repo.warehouse_events의 한 줄을 적용한다."""
        k, x = e["k"], e.get("extra") or {}
        self.applied[k] += 1
        if k == 0:
            self.material_in(e["ts"], e["ref"], e["item"], int(e["qty"]))
        elif k == 1:
            self.material_out(e["ts"], e["ref"], e["item"], int(e["qty"]))
        elif k == 2:
            self.product_in(e["ts"], e["ref"], e["item"], int(x["good"]), e["order_id"], bool(x["shipped"]))
        else:
            self.product_out(e["ts"], e["ref"], e["item"], int(e["qty"]), [(a, int(b)) for a, b in (x or [])])

    def summary(self) -> dict:
        out: dict[str, dict] = {}
        for p in self.pallets.values():
            d = out.setdefault(p.wh, {}).setdefault(p.item, {"qty": 0, "pallets": 0, "waiting": 0, "free": 0})
            d["qty"] += p.qty
            d["pallets"] += 1
            if p.wh == "product":
                d["waiting" if p.order_id else "free"] += p.qty
        return out
