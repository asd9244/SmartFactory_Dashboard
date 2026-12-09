import { useEffect, useRef, useState } from "react";
import { api, type Warehouse, type WhMove, type WhPallet, type WhRack } from "./api";
import { useFold } from "./Fold";
import { PRODUCT_COLOR } from "./labels";
import { formatMD } from "./time";

// 창고 현황(결정 0028): 입고장 → 자재창고 → 생산라인 → 제품창고 → 출하장을 한 평면도에 그린다.
// 팔레트는 서버 장부(랙 번지)를 그대로 그리고, 새 입·출고 기록이 오면 그 창고의 지게차가 옮기는 모습을 보여 준다.
// 공장에는 영향이 없다(이미 일어난 기록을 보여 주기만).

const POLL_MS = 1000;
const W = 1200, H = 690;
const CELL_W = 64, LEVEL_H = 22;               // 랙 칸 너비, 단 높이
const MAT_COLOR: Record<string, string> = { "탄소강 환봉": "#52525b", "스테인리스 환봉": "#64748b" };
const itemColor = (wh: string, item: string) => (wh === "material" ? MAT_COLOR[item] : PRODUCT_COLOR[item]) ?? "#999";

// ---- 평면도 배치 ----
type Pt = { x: number; y: number };
type Zone = { x: number; y: number; w: number; h: number };
const DOCK_IN: Zone = { x: 20, y: 40, w: 150, h: 230 };       // 입고장
const DOCK_OUT: Zone = { x: 20, y: 350, w: 150, h: 320 };     // 출하장
const LINE: Zone = { x: 1010, y: 40, w: 170, h: 630 };        // 생산라인
const WH_MAT: Zone = { x: 210, y: 40, w: 760, h: 230 };
const WH_PROD: Zone = { x: 210, y: 350, w: 760, h: 320 };
const RACK_X = WH_MAT.x + 120;                                  // 랙 첫 칸의 x
// 통로(가로) y. 랙은 통로 위나 아래에 붙는다
const AISLE_MAT = WH_MAT.y + 125;
const AISLE_PROD = [WH_PROD.y + 120, WH_PROD.y + 290];   // 통로1 위·아래, 통로2 위에 랙
const CORR_L = WH_MAT.x + 30, CORR_R = WH_MAT.x + WH_MAT.w - 30;   // 세로 통로(창고 양 끝)

type RackGeo = { rack: WhRack; x: number; y: number; aisle: number; above: boolean };
function rackGeos(racks: WhRack[]): RackGeo[] {
  const out: RackGeo[] = [];
  const mats = racks.filter((r) => r.wh === "material");
  const prods = racks.filter((r) => r.wh === "product");
  mats.forEach((r, i) => {   // 통로 위 1개, 아래 1개
    const above = i === 0;
    const h = r.levels * LEVEL_H;
    out.push({ rack: r, x: RACK_X, y: above ? AISLE_MAT - 22 - h : AISLE_MAT + 22, aisle: AISLE_MAT, above });
  });
  prods.forEach((r, i) => {  // 통로1 위, 통로1 아래, 통로2 아래 …
    const h = r.levels * LEVEL_H;
    const aisle = AISLE_PROD[i === 0 ? 0 : i === 1 ? 0 : 1];
    const above = i === 0 || i === 2;
    out.push({ rack: r, x: RACK_X, y: above ? aisle - 22 - h : aisle + 22, aisle, above });
  });
  return out;
}

// 번지 -> (그릴 칸, 지게차가 서는 통로 위 점)
function locPoint(geos: RackGeo[], loc: string): { cell: Zone; stop: Pt; aisle: number } | null {
  const m = /^(.+)-(\d+)-(\d+)$/.exec(loc);
  if (!m) return null;
  const g = geos.find((x) => x.rack.id === m[1]);
  if (!g) return null;
  const bay = Number(m[2]), lv = Number(m[3]);
  const x = g.x + (bay - 1) * CELL_W;
  // 1단이 통로 쪽(지게차에서 가까운 쪽)
  const y = g.above ? g.y + (g.rack.levels - lv) * LEVEL_H : g.y + (lv - 1) * LEVEL_H;
  return { cell: { x: x + 3, y: y + 2, w: CELL_W - 6, h: LEVEL_H - 4 }, stop: { x: x + CELL_W / 2, y: g.aisle }, aisle: g.aisle };
}

// 이름 붙은 곳(입고장, 생산라인 등) -> 지게차가 서는 점과 그 점의 통로
function placePoint(wh: string, name: string): { stop: Pt; aisle: number } {
  if (wh === "material") {
    if (name === "입고장") return { stop: { x: WH_MAT.x - 2, y: AISLE_MAT }, aisle: AISLE_MAT };
    return { stop: { x: WH_MAT.x + WH_MAT.w + 2, y: AISLE_MAT }, aisle: AISLE_MAT };   // 생산라인 입구
  }
  if (name === "출하장") return { stop: { x: WH_PROD.x - 2, y: AISLE_PROD[1] }, aisle: AISLE_PROD[1] };
  return { stop: { x: WH_PROD.x + WH_PROD.w + 2, y: AISLE_PROD[0] }, aisle: AISLE_PROD[0] };   // 검사장(생산라인 출구)
}

// 통로를 따라가는 길: 같은 통로면 바로, 아니면 가까운 세로 통로로 돌아간다
function route(a: Pt, aA: number, b: Pt, aB: number): Pt[] {
  if (aA === aB) return [a, { x: b.x, y: aB }, b];
  const corr = Math.abs(a.x - CORR_L) + Math.abs(b.x - CORR_L) <= Math.abs(a.x - CORR_R) + Math.abs(b.x - CORR_R) ? CORR_L : CORR_R;
  return [a, { x: corr, y: aA }, { x: corr, y: aB }, b];
}

const HOME: Record<string, { p: Pt; aisle: number }> = {
  material: { p: { x: CORR_L + 20, y: AISLE_MAT }, aisle: AISLE_MAT },
  product: { p: { x: CORR_L + 20, y: AISLE_PROD[0] }, aisle: AISLE_PROD[0] },
};

// ---- 지게차 움직임 ----
type Task = { move: WhMove; wh: "material" | "product" };
type Lift = { pos: Pt; aisle: number; path: Pt[]; seg: number; carry: string | null; task: Task | null; phase: 0 | 1;
  hold: number };

const whOf = (m: WhMove): "material" | "product" => (m.kind.startsWith("자재") ? "material" : "product");

function endpoints(geos: RackGeo[], t: Task) {
  const at = (name: string) => locPoint(geos, name) ?? { ...placePoint(t.wh, name), cell: null };
  return { from: at(t.move.from), to: at(t.move.to) };
}

export function WarehousePage() {
  const [data, setData] = useState<Warehouse>();
  const [err, setErr] = useState<string>();
  const [, setFrame] = useState(0);
  const seen = useRef<number | null>(null);
  const queue = useRef<Record<string, Task[]>>({ material: [], product: [] });
  const lifts = useRef<Record<string, Lift>>({
    material: { pos: HOME.material.p, aisle: HOME.material.aisle, path: [], seg: 0, carry: null, task: null, phase: 0, hold: 0 },
    product: { pos: HOME.product.p, aisle: HOME.product.aisle, path: [], seg: 0, carry: null, task: null, phase: 0, hold: 0 },
  });
  const geosRef = useRef<RackGeo[]>([]);

  // 1초마다 장부를 받고, 처음 본 기록만 지게차 일감으로 넣는다(화면을 처음 열 때의 기록은 움직이지 않는다)
  useEffect(() => {
    let alive = true;
    const tick = () => api.warehouse().then((d) => {
      if (!alive) return;
      setErr(undefined);
      setData(d);
      geosRef.current = rackGeos(d.racks);
      const last = d.moves.length ? d.moves[d.moves.length - 1].seq : 0;
      if (seen.current === null || last < seen.current) seen.current = last;   // 처음이거나 공장을 새로 켬
      for (const m of d.moves) {
        if (m.seq > seen.current) queue.current[whOf(m)].push({ move: m, wh: whOf(m) });
      }
      seen.current = Math.max(seen.current, last);
      for (const k of ["material", "product"]) {   // 너무 밀리면 오래된 일감은 건너뛴다(장부에는 이미 반영)
        const q = queue.current[k];
        if (q.length > 12) q.splice(0, q.length - 12);
      }
    }).catch((e) => alive && setErr(String(e)));
    tick();
    const id = setInterval(tick, POLL_MS);
    return () => { alive = false; clearInterval(id); };
  }, []);

  // 지게차 움직임: 일감을 하나씩. 밀린 일감이 많을수록 빨리 달린다
  useEffect(() => {
    let raf = 0, last = performance.now();
    const step = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      for (const k of ["material", "product"] as const) {
        const L = lifts.current[k], q = queue.current[k];
        const speed = 420 * Math.max(1, (q.length + (L.task ? 1 : 0)) / 2);   // px/초
        if (L.hold > 0) { L.hold -= dt; continue; }
        if (L.seg >= L.path.length - 1) {
          // 길 끝: 싣기 -> 내리기 -> 다음 일감(없으면 제자리로)
          if (L.task && L.phase === 0) {
            const { to } = endpoints(geosRef.current, L.task);
            L.carry = L.task.move.item;
            L.path = route(L.pos, L.aisle, to.stop, to.aisle); L.seg = 0; L.aisle = to.aisle; L.phase = 1; L.hold = 0.15;
          } else {
            if (L.task) { L.task = null; L.carry = null; L.hold = 0.15; continue; }
            const next = q.shift();
            if (next) {
              const { from } = endpoints(geosRef.current, next);
              L.task = next; L.phase = 0;
              L.path = route(L.pos, L.aisle, from.stop, from.aisle); L.seg = 0; L.aisle = from.aisle;
            } else if (Math.hypot(L.pos.x - HOME[k].p.x, L.pos.y - HOME[k].p.y) > 1) {
              L.path = route(L.pos, L.aisle, HOME[k].p, HOME[k].aisle); L.seg = 0; L.aisle = HOME[k].aisle;
            }
          }
          continue;
        }
        let move = speed * dt;
        while (move > 0 && L.seg < L.path.length - 1) {
          const b = L.path[L.seg + 1];
          const d = Math.hypot(b.x - L.pos.x, b.y - L.pos.y);
          if (d <= move) { L.pos = b; L.seg++; move -= d; } else {
            L.pos = { x: L.pos.x + ((b.x - L.pos.x) / d) * move, y: L.pos.y + ((b.y - L.pos.y) / d) * move };
            move = 0;
          }
        }
      }
      setFrame((f) => (f + 1) % 1e6);
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, []);

  const fold = useFold([...(data?.moves ?? [])].reverse());
  if (err && !data) return <p className="error">연결 문제: {err}</p>;
  if (!data) return <p className="muted">불러오는 중…</p>;
  const geos = rackGeos(data.racks);

  // 지게차가 아직 내려놓지 않은 입고 팔레트는 숨기고, 아직 집어 가지 않은 출고 팔레트는 원래 자리에 남겨 보인다
  const pending = [...Object.values(queue.current).flat(), ...Object.values(lifts.current).map((l) => l.task).filter(Boolean) as Task[]];
  const hideIn = new Set<string>(), ghost: WhPallet[] = [];
  for (const t of pending) {
    const m = t.move;
    const picked = lifts.current[t.wh].task === t && lifts.current[t.wh].phase === 1;
    if (m.kind.endsWith("입고")) hideIn.add(m.pallet);   // 내려놓을 때까지 숨김
    else if (!picked && !data.pallets.some((p) => p.id === m.pallet) && locPoint(geos, m.from)) {
      // 다 꺼내 장부에서 사라진 팔레트: 지게차가 집을 때까지 원래 번지에 보인다
      ghost.push({ id: m.pallet, wh: t.wh, item: m.item, qty: m.qty, loc: m.from, since: m.ts, order_id: null });
    }
  }
  const shown = [...data.pallets.filter((p) => !hideIn.has(p.id)), ...ghost.filter((g) => !data.pallets.some((p) => p.id === g.id))];

  return (
    <>
      {err && <p className="error">연결 문제: {err}</p>}
      <section className="card">
        <h2>창고 평면도 <span className="sub">{formatMD(data.ts)} 기준</span></h2>
        <p className="sub">
          자재(환봉)는 입고장에서 자재창고 랙에 쌓였다가 생산라인으로 나가고, 검사를 마친 제품은 제품창고 랙에 쌓였다가 출하장으로 나갑니다.
          네모 한 칸이 랙 번지(랙-칸-단) 하나, 색칠된 것이 팔레트입니다. 새 입·출고가 생기면 그 창고의 지게차가 옮깁니다.
          팔레트에 마우스를 올리면 번지와 내용이 보입니다. 공장에는 영향이 없는 그림입니다.
        </p>
        <LiftStatus lifts={lifts.current} queue={queue.current} />
        <svg viewBox={`0 0 ${W} ${H}`} className="wh-plan" role="img" aria-label="창고 평면도">
          <ZoneBox z={DOCK_IN} label="입고장" sub="자재 입고" truck />
          <ZoneBox z={DOCK_OUT} label="출하장" sub="제품 출고" truck />
          <ZoneBox z={LINE} label="생산라인" sub="선반 → 밀링 → 연마 → 검사" />
          <text x={LINE.x + 12} y={AISLE_MAT + 4} className="wh-door">◀ 입구(자재)</text>
          <text x={LINE.x + 12} y={AISLE_PROD[0] + 4} className="wh-door">▶ 출구(검사장)</text>
          <ZoneBox z={WH_MAT} label="자재창고" sub={sumText(data, "material")} inline />
          <ZoneBox z={WH_PROD} label="제품창고" sub={sumText(data, "product")} inline />
          {[AISLE_MAT, ...AISLE_PROD].map((y) => (
            <line key={y} x1={WH_MAT.x - 40} x2={WH_MAT.x + WH_MAT.w + 40} y1={y} y2={y} className="wh-aisle" />
          ))}
          <line x1={CORR_L} x2={CORR_L} y1={AISLE_PROD[0]} y2={AISLE_PROD[1]} className="wh-aisle" />
          <line x1={CORR_R} x2={CORR_R} y1={AISLE_PROD[0]} y2={AISLE_PROD[1]} className="wh-aisle" />
          {geos.map((g) => <RackView key={g.rack.id} g={g} />)}
          {shown.map((p) => {
            const lp = locPoint(geos, p.loc);
            if (!lp) return null;
            const c = itemColor(p.wh, p.item);
            return (
              <g key={p.id}>
                <title>{`${p.loc}: ${p.wh === "material" ? `${p.item} 발주 ${p.id}` : `제품 ${p.item} LOT ${p.id}`} ${p.qty}개` +
                  (p.wh === "product" ? (p.order_id ? ` · 주문 ${p.order_id} 출하 대기` : " · 여유 재고") : "")}</title>
                <rect x={lp.cell.x} y={lp.cell.y} width={lp.cell.w} height={lp.cell.h} rx={3}
                      style={{ fill: c, fillOpacity: 0.22, stroke: c }} />
                <rect x={lp.cell.x} y={lp.cell.y} width={5} height={lp.cell.h} rx={2} style={{ fill: c }} />
                <text x={lp.cell.x + lp.cell.w / 2 + 2} y={lp.cell.y + lp.cell.h / 2 + 4} textAnchor="middle" className="wh-qty">
                  {p.qty}{p.wh === "product" && !p.order_id ? "*" : ""}
                </text>
              </g>
            );
          })}
          <Floor data={data} />
          {(["material", "product"] as const).map((k) => <LiftView key={k} k={k} L={lifts.current[k]} />)}
        </svg>
        <Legend data={data} />
      </section>

      <section className="card">
        <h2>최근 입·출고 기록 <span className="sub">최근 것부터</span></h2>
        <div className="table-wrap">
          <table>
            <thead><tr><th>공장 시각</th><th>구분</th><th>품목</th><th className="num">수량</th><th>어디서</th><th>어디로</th><th>관련</th><th>메모</th></tr></thead>
            <tbody>
              {fold.shown.map((m) => (
                <tr key={m.seq}>
                  <td className="small">{formatMD(m.ts)}</td><td>{m.kind}</td>
                  <td>{m.kind.startsWith("자재") ? m.item : `제품 ${m.item}`}</td><td className="num">{m.qty}</td>
                  <td className="mono small">{m.from}</td><td className="mono small">{m.to}</td>
                  <td className="mono small">{m.ref}</td><td className="small muted">{m.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {fold.toggle}
      </section>
    </>
  );
}

function sumText(d: Warehouse, wh: string): string {
  const s = d.summary[wh] ?? {};
  const items = Object.entries(s).map(([k, v]) => `${wh === "material" ? k.replace(" 환봉", "") : k} ${v.qty.toLocaleString()}개`);
  const cells = d.racks.filter((r) => r.wh === wh).reduce((a, r) => a + r.bays * r.levels, 0);
  const used = d.pallets.filter((p) => p.wh === wh && !p.loc.startsWith("바닥")).length;
  return `${items.join(" · ") || "비어 있음"} · 번지 ${used}/${cells}칸 사용`;
}

function ZoneBox({ z, label, sub, truck, inline }: { z: Zone; label: string; sub: string; truck?: boolean; inline?: boolean }) {
  return (
    <g>
      <rect x={z.x} y={z.y} width={z.w} height={z.h} rx={8} className="wh-zone" />
      <text x={z.x + 12} y={z.y + 20} className="wh-label">{label}</text>
      <text x={z.x + (inline ? 84 : 12)} y={z.y + (inline ? 20 : 37)} className="wh-sub">{sub}</text>
      {truck && (
        <g transform={`translate(${z.x + 30}, ${z.y + z.h / 2 - 10})`} className="wh-truck" aria-hidden>
          <rect x={0} y={0} width={62} height={30} rx={3} />
          <rect x={62} y={10} width={22} height={20} rx={3} />
          <circle cx={14} cy={34} r={6} /><circle cx={70} cy={34} r={6} />
        </g>
      )}
    </g>
  );
}

function RackView({ g }: { g: RackGeo }) {
  const { rack } = g;
  const h = rack.levels * LEVEL_H;
  return (
    <g>
      <text x={g.x - 10} y={g.y + h / 2 + 4} textAnchor="end" className="wh-rack">
        {rack.id} {rack.wh === "material" ? rack.item.replace(" 환봉", "") : `제품 ${rack.item}`}
      </text>
      {Array.from({ length: rack.bays }, (_, b) => Array.from({ length: rack.levels }, (_, l) => (
        <rect key={`${b}-${l}`} x={g.x + b * CELL_W + 1} y={g.y + l * LEVEL_H} width={CELL_W - 2} height={LEVEL_H - 1}
              className="wh-cell" />
      )))}
      {Array.from({ length: rack.bays }, (_, b) => (
        <text key={b} x={g.x + b * CELL_W + CELL_W / 2} y={g.above ? g.y - 4 : g.y + h + 11} textAnchor="middle" className="wh-bay">
          {String(b + 1).padStart(2, "0")}
        </text>
      ))}
    </g>
  );
}

// 랙이 꽉 찼을 때 바닥 임시 적치
function Floor({ data }: { data: Warehouse }) {
  const fl = data.pallets.filter((p) => p.loc.startsWith("바닥"));
  if (!fl.length) return null;
  return (
    <text x={WH_MAT.x + WH_MAT.w - 12} y={WH_PROD.y + 20} textAnchor="end" className="wh-sub">
      바닥 임시 적치 {fl.length}개(랙이 꽉 참)
    </text>
  );
}

function LiftView({ k, L }: { k: string; L: Lift }) {
  const c = L.carry ? itemColor(k, L.carry) : null;
  return (
    <g transform={`translate(${L.pos.x}, ${L.pos.y})`} className="wh-lift">
      <title>{`지게차 ${k === "material" ? 1 : 2}(${k === "material" ? "자재" : "제품"}창고)`}</title>
      <rect x={-13} y={-9} width={22} height={18} rx={4} className="body" />
      <line x1={9} x2={17} y1={-5} y2={-5} className="fork" /><line x1={9} x2={17} y1={5} y2={5} className="fork" />
      {c && <rect x={10} y={-8} width={12} height={16} rx={2} style={{ fill: c }} />}
      <text x={-2} y={4} textAnchor="middle" className="num-in">{k === "material" ? 1 : 2}</text>
    </g>
  );
}

function LiftStatus({ lifts, queue }: { lifts: Record<string, Lift>; queue: Record<string, Task[]> }) {
  const line = (k: string, name: string) => {
    const L = lifts[k], t = L.task?.move, n = queue[k].length;
    return (
      <span key={k}>
        <b>{name}</b>{" "}
        {t ? `${t.kind}: ${t.kind.startsWith("자재") ? t.item : `제품 ${t.item}`} ${t.qty}개, ${t.from} → ${t.to} (${formatMD(t.ts)})`
          : "대기 중"}
        {n > 0 && <span className="muted"> · 밀린 일 {n}건</span>}
      </span>
    );
  };
  return <p className="wh-status small">{line("material", "지게차 1(자재)")}{line("product", "지게차 2(제품)")}</p>;
}

function Legend({ data }: { data: Warehouse }) {
  const reserved = Object.entries(data.reserved).filter(([, n]) => n > 0);
  return (
    <div className="legend small" style={{ marginTop: 8 }}>
      {Object.entries(MAT_COLOR).map(([m, c]) => <span key={m}><span className="swatch" style={{ background: c }} /> {m}</span>)}
      {Object.entries(PRODUCT_COLOR).map(([p, c]) => <span key={p}><span className="swatch" style={{ background: c }} /> 제품 {p}</span>)}
      <span className="muted">숫자 = 팔레트 수량, * = 여유 재고(주문에 묶이지 않은 양품)
        {reserved.length > 0 && ` · 여유 재고 중 출하 전 주문에 배정된 것: ${reserved.map(([p, n]) => `${p} ${n}개`).join(", ")}`}</span>
    </div>
  );
}
