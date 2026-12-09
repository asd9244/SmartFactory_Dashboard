import { useState } from "react";
import { api, type Lot, type WorkOrder } from "./api";
import { useFold } from "./Fold";
import { LOT_STATUS, WO_STATUS, pct } from "./labels";
import { formatShort } from "./time";
import { usePoll } from "./usePoll";

const POLL_MS = 2000;
const LOT_LIMIT = 100;   // 최근 LOT 이만큼을 받아 화면에서 정렬·거르기

type SortKey = "lot" | "order" | "product" | "qty" | "steps" | "good" | "failed" | "rate" | "due" | "status";
const STATUS_ORDER: Record<string, number> = { WAITING: 0, RUNNING: 1, DONE: 2 };
const rate = (l: Lot) => (l.inspected ? l.failed / l.inspected : null);
const SORT_VALUE: Record<SortKey, (l: Lot) => string | number | null> = {
  lot: (l) => l.lot_id, order: (l) => l.order_id, product: (l) => l.product, qty: (l) => l.qty,
  steps: (l) => l.steps_done, good: (l) => l.good, failed: (l) => l.failed, rate,
  due: (l) => l.due_ts, status: (l) => STATUS_ORDER[l.status] ?? 9,
};

// 작업지시·실적: LOT 목록과 진행, LOT 추적, 설비별 작업지시
export function WorkPage({ machineIds, defectAlert = 0.05 }: { machineIds: string[]; defectAlert?: number }) {
  const lots = usePoll(() => api.lots(LOT_LIMIT), POLL_MS);
  const [selected, setSelected] = useState<string>();
  const [machine, setMachine] = useState<string>("");
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>();
  const [status, setStatus] = useState("");
  const [product, setProduct] = useState("");
  const [overOnly, setOverOnly] = useState(false);

  const all = lots.data ?? [];
  const products = [...new Set(all.map((l) => l.product))].sort();
  const over = (l: Lot) => (rate(l) ?? 0) > defectAlert;
  let rows = all.filter((l) => (!status || l.status === status) && (!product || l.product === product) && (!overOnly || over(l)));
  if (sort) {
    const f = SORT_VALUE[sort.key];
    // 값이 없는 줄(검사 전 불량률 등)은 정렬 방향과 상관없이 맨 아래
    rows = [...rows].sort((a, b) => {
      const x = f(a), y = f(b);
      if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
      const c = x < y ? -1 : x > y ? 1 : 0;
      return sort.desc ? -c : c;
    });
  }
  const fold = useFold(rows);
  // 같은 열을 다시 누르면 방향이 바뀌고, 세 번째에는 정렬을 끈다(받은 순서 = 최근 LOT부터)
  const clickSort = (key: SortKey) =>
    setSort((s) => (s?.key !== key ? { key, desc: true } : s.desc ? { key, desc: false } : undefined));
  const th = (key: SortKey, label: string, num = false) => (
    <th className={num ? "num" : undefined} aria-sort={sort?.key === key ? (sort.desc ? "descending" : "ascending") : undefined}>
      <button className="sort" onClick={() => clickSort(key)} title="눌러서 정렬">
        {label}<span aria-hidden className="arrow">{sort?.key === key ? (sort.desc ? " ▼" : " ▲") : " ↕"}</span>
      </button>
    </th>
  );

  return (
    <>
      <section className="card">
        <h2>제품 LOT</h2>
        <p className="sub">
          주문을 최대 50개씩 나눈 묶음입니다. LOT 하나가 선반 → 밀링 → 연마 → 검사를 함께 거칩니다. 줄을 누르면 LOT 추적이 열립니다.
          열 제목을 누르면 정렬합니다. 불량률이 기준({pct(defectAlert)})을 넘으면 빨간색입니다. 최근 LOT {LOT_LIMIT}개 안에서 보여 줍니다.
        </p>
        <div className="filters">
          <label>
            상태{" "}
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">전체</option>
              {Object.entries(LOT_STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label>
            제품{" "}
            <select value={product} onChange={(e) => setProduct(e.target.value)}>
              <option value="">전체</option>
              {products.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
          </label>
          <label>
            <input type="checkbox" checked={overOnly} onChange={(e) => setOverOnly(e.target.checked)} /> 불량률 기준 초과만
          </label>
          <span className="muted small">{rows.length}개</span>
        </div>
        {lots.error && <p className="error">연결 문제: {lots.error}</p>}
        <div className="table-wrap">
          <table className="clickable">
            <thead>
              <tr>
                {th("lot", "LOT")}{th("order", "주문 · 고객")}{th("product", "제품")}{th("qty", "수량", true)}{th("steps", "진행")}
                {th("good", "양품", true)}{th("failed", "불량", true)}{th("rate", "불량률", true)}
                {th("due", "납기")}{th("status", "상태")}
              </tr>
            </thead>
            <tbody>
              {fold.shown.map((l) => (
                <tr key={l.lot_id} onClick={() => setSelected(l.lot_id)}
                    className={l.lot_id === selected ? "selected" : ""} tabIndex={0}
                    onKeyDown={(e) => e.key === "Enter" && setSelected(l.lot_id)}>
                  <td className="mono">{l.lot_id}</td>
                  <td>{l.order_id} <span className="muted">{l.customer}</span></td>
                  <td>{l.product}</td>
                  <td className="num">{l.qty}</td>
                  <td><LotSteps lot={l} /></td>
                  <td className="num">{l.good}</td>
                  <td className={over(l) ? "num alert" : "num"}>{l.failed}</td>
                  <td className={over(l) ? "num alert" : "num"} title={over(l) ? `기준 ${pct(defectAlert)} 초과` : undefined}>
                    {l.inspected ? pct(l.failed / l.inspected) : "—"}
                  </td>
                  <td>{formatShort(l.due_ts)}</td>
                  <td>{LOT_STATUS[l.status]}</td>
                </tr>
              ))}
              {lots.data && rows.length === 0 && <tr><td colSpan={10} className="muted">조건에 맞는 LOT이 없습니다.</td></tr>}
            </tbody>
          </table>
        </div>
        {fold.toggle}
      </section>

      {selected && <LotTraceCard lotId={selected} onClose={() => setSelected(undefined)} />}

      <section className="card">
        <div className="filters">
          <h2>작업지시</h2>
          <label>
            설비{" "}
            <select value={machine} onChange={(e) => setMachine(e.target.value)}>
              <option value="">전체</option>
              {machineIds.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
          </label>
        </div>
        <WorkOrderTable machineId={machine || undefined} />
      </section>
    </>
  );
}

// 공정 4칸: 끝난 공정은 채우고, 지금 공정은 테두리
function LotSteps({ lot }: { lot: Lot }) {
  return (
    <span className="steps" aria-label={`공정 ${lot.steps_done}/${lot.steps_total} 완료`}>
      {Array.from({ length: lot.steps_total }, (_, i) => (
        <i key={i} className={i < lot.steps_done ? "done" : i === lot.steps_done && lot.status === "RUNNING" ? "now" : ""} />
      ))}
      <span className="muted small"> {lot.current_process ?? "완료"}</span>
    </span>
  );
}

function LotTraceCard({ lotId, onClose }: { lotId: string; onClose: () => void }) {
  const { data, error } = usePoll(() => api.lotTrace(lotId), POLL_MS, [lotId]);
  const failFold = useFold(data?.failed_pieces ?? []);
  return (
    <section className="card trace">
      <div className="filters">
        <h2>LOT 추적 <span className="mono">{lotId}</span></h2>
        <button className="link" onClick={onClose}>닫기</button>
      </div>
      {error && <p className="error">연결 문제: {error}</p>}
      {data && (
        <>
          <p className="chain">
            <span>환봉 LOT <strong className="mono">{data.lot.material_lot}</strong></span>
            <span aria-hidden>→</span>
            <span>제품 LOT <strong className="mono">{data.lot.lot_id}</strong> ({data.lot.product} {data.lot.qty}개)</span>
            <span aria-hidden>→</span>
            <span>주문 <strong className="mono">{data.lot.order_id}</strong> {data.lot.customer}, 납기 {formatShort(data.lot.due_ts)}</span>
          </p>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>공정</th><th>설비</th><th>계획</th><th>실제</th><th className="num">생산</th><th>상태</th>
                </tr>
              </thead>
              <tbody>
                {data.work_orders.map((w) => (
                  <tr key={w.wo_id}>
                    <td>{w.seq}. {w.process}</td>
                    <td><strong>{w.machine_id}</strong></td>
                    <td className="small">{formatShort(w.planned_start)} ~ {formatShort(w.planned_end)}</td>
                    <td className="small">
                      {w.actual_start ? formatShort(w.actual_start) : "—"} ~ {w.actual_end ? formatShort(w.actual_end) : ""}
                    </td>
                    <td className="num">{w.produced}/{w.qty}</td>
                    <td>{WO_STATUS[w.status]}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <h3>검사 불합격 ({data.failed_pieces.length}개, 폐기)</h3>
          {data.failed_pieces.length === 0 ? (
            <p className="sub">불합격 제품이 없습니다{data.lot.inspected < data.lot.qty ? " (아직 검사 중)" : ""}.</p>
          ) : (
            <table>
              <thead><tr><th className="num">제품 번호</th><th className="num">측정 외경(mm)</th><th>검사 시각</th></tr></thead>
              <tbody>
                {failFold.shown.map((p) => (
                  <tr key={p.piece}><td className="num">{p.piece}</td><td className="num">{p.diameter.toFixed(4)}</td><td>{formatShort(p.ts)}</td></tr>
                ))}
              </tbody>
            </table>
          )}
          {failFold.toggle}
        </>
      )}
    </section>
  );
}

function WorkOrderTable({ machineId }: { machineId?: string }) {
  const { data, error } = usePoll(() => api.workOrders(machineId, 100), POLL_MS, [machineId]);
  const fold = useFold(data ?? []);
  return (
    <>
      {error && <p className="error">연결 문제: {error}</p>}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>작업지시</th><th>설비</th><th>공정</th><th>제품</th><th>진행률</th>
              <th>계획 시작</th><th>계획 종료</th><th>실제 시작</th><th>실제 종료</th><th>상태</th>
            </tr>
          </thead>
          <tbody>
            {fold.shown.map((w: WorkOrder) => (
              <tr key={w.wo_id}>
                <td className="mono">{w.wo_id}</td>
                <td>{w.machine_id}</td>
                <td>{w.process}</td>
                <td>{w.product}</td>
                <td><Progress value={w.progress} label={`${w.produced}/${w.qty}`} /></td>
                <td className="small">{formatShort(w.planned_start)}</td>
                <td className="small">{formatShort(w.planned_end)}</td>
                <td className="small">{w.actual_start ? formatShort(w.actual_start) : "—"}</td>
                <td className="small">{w.actual_end ? formatShort(w.actual_end) : "—"}</td>
                <td>{WO_STATUS[w.status]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {fold.toggle}
    </>
  );
}

function Progress({ value, label }: { value: number; label: string }) {
  return (
    <span className="progress" role="progressbar" aria-valuenow={Math.round(value * 100)} aria-valuemin={0} aria-valuemax={100}>
      <span className="track"><span className="fill" style={{ width: `${value * 100}%` }} /></span>
      <span className="small">{label}</span>
    </span>
  );
}
