import { useMemo, useState } from "react";
import { api, type Gantt, type ScheduleRun } from "./api";
import { useFold } from "./Fold";
import { GanttChart, type GBar } from "./GanttChart";
import { BAR_STATUS, PRODUCT_COLOR, TRIGGER_TEXT } from "./labels";
import { formatFactoryTime, formatShort } from "./time";
import { usePoll } from "./usePoll";

const ms = (iso: string) => new Date(iso).getTime();
const METHOD_TEXT: Record<string, string> = { cpsat: "OR-Tools CP-SAT", edd: "납기 빠른 순(EDD)", fifo: "만든 순서(4일차 방식)" };

function triggerText(t: string) {
  return t.split(",").map((x) => {
    const [k, m] = x.split(":");
    return (TRIGGER_TEXT[k] ?? k) + (m ? ` ${m}` : "");
  }).join(", ");
}

// 스케줄(5일차): 설비별 간트 차트(위 = 계획, 아래 = 실제), 고장·계획 보전 구간, 재스케줄 전후 비교
export function SchedulePage() {
  const [back, setBack] = useState(24);
  const [showTable, setShowTable] = useState(false);
  const [msg, setMsg] = useState<string>();
  const g = usePoll(() => api.schedule(back), 3000, [back]);
  const d = g.data;

  const bars = useMemo(() => (d ? toBars(d) : []), [d]);
  const doRun = async () => {
    setMsg(undefined);
    try {
      await api.reschedule();
      setMsg("다시 계획을 요청했습니다. 1초 안에 아래 \"재스케줄 전후\"가 바뀝니다.");
    } catch (e) {
      setMsg(`요청하지 못했습니다: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  return (
    <>
      <div className="filters">
        <div className="seg" role="group" aria-label="지난 기간">
          {[24, 72].map((h) => (
            <button key={h} className={back === h ? "active" : ""} aria-pressed={back === h} onClick={() => setBack(h)}>
              지난 {h}시간
            </button>
          ))}
        </div>
        <button onClick={doRun} disabled={!d || d.method === "fifo"}>지금 다시 계획</button>
        {d && <span className="sub">배정 방식: {METHOD_TEXT[d.method] ?? d.method}</span>}
      </div>
      {msg && <p className="sub" role="status">{msg}</p>}
      {g.error && <p className="error">연결 문제: {g.error}</p>}

      <section className="card">
        <h2>
          설비별 간트 차트 <span className="sub">각 줄 위 = 계획, 아래 = 실제. 앞으로 {d ? Math.round((ms(d.window_end) - ms(d.now)) / 3600_000) : 72}시간</span>
          <button className="link" onClick={() => setShowTable((v) => !v)}>{showTable ? "차트로 보기" : "표로 보기"}</button>
        </h2>
        <Legend />
        {d && !showTable && (
          <GanttChart machines={d.machines} bars={bars} now={ms(d.now)} from={ms(d.window_start)} to={ms(d.window_end)} />
        )}
        {d && showTable && <BarTable d={d} />}
      </section>

      {d && <RunCompare d={d} />}
    </>
  );
}

function toBars(d: Gantt): GBar[] {
  const now = ms(d.now);
  const out: GBar[] = [];
  for (const b of d.bars) {
    const head = `${b.wo_id} (제품 ${b.product}, ${b.qty}개)\n주문 ${b.order_id}, 납기 ${formatShort(b.due_ts)}\n상태: ${BAR_STATUS[b.status]}`;
    out.push({ machine: b.machine_id, start: ms(b.planned_start), end: ms(b.planned_end), kind: "plan", product: b.product,
               held: b.status === "held",
               tip: `${head}\n계획 ${formatShort(b.planned_start)} ~ ${formatShort(b.planned_end)}` });
    if (b.actual_start) {
      const end = b.actual_end ? ms(b.actual_end) : now;
      out.push({ machine: b.machine_id, start: ms(b.actual_start), end, kind: "actual", product: b.product,
                 tip: `${head}\n실제 ${formatShort(b.actual_start)} ~ ${b.actual_end ? formatShort(b.actual_end) : "가공 중"}` });
    }
  }
  for (const x of d.downs) {
    const what = x.state === "BREAKDOWN" ? "고장 정지" : "계획 보전";
    out.push({ machine: x.machine_id, start: ms(x.start), end: x.end ? ms(x.end) : now, kind: x.state,
               tip: `${x.machine_id} ${what}\n${formatShort(x.start)} ~ ${x.end ? formatShort(x.end) : "진행 중"}` });
  }
  return out;
}

function Legend() {
  return (
    <div className="legend" aria-label="범례">
      {Object.entries(PRODUCT_COLOR).map(([p, c]) => (
        <span key={p}><span className="swatch" style={{ background: c }} /> 제품 {p}</span>
      ))}
      <span><span className="swatch plan" /> 계획(점선 = MES 대기, 다시 계획 가능)</span>
      <span><span className="swatch" style={{ background: "#555" }} /> 실제</span>
      <span><span className="swatch" style={{ background: "#c62828" }} /> 고장 정지</span>
      <span><span className="swatch" style={{ background: "#8c8c8c" }} /> 계획 보전</span>
    </div>
  );
}

function BarTable({ d }: { d: Gantt }) {
  const rows = [...d.bars].sort((a, b) => a.machine_id.localeCompare(b.machine_id) || ms(a.planned_start) - ms(b.planned_start));
  const fold = useFold(rows);
  return (
    <>
    <table>
      <thead><tr><th>설비</th><th>작업지시</th><th>제품</th><th>계획</th><th>실제</th><th>납기</th><th>상태</th></tr></thead>
      <tbody>
        {fold.shown.map((b) => (
          <tr key={b.wo_id}>
            <td>{b.machine_id}</td><td>{b.wo_id}</td><td>{b.product}</td>
            <td>{formatShort(b.planned_start)} ~ {formatShort(b.planned_end)}</td>
            <td>{b.actual_start ? `${formatShort(b.actual_start)} ~ ${b.actual_end ? formatShort(b.actual_end) : "가공 중"}` : "—"}</td>
            <td>{formatShort(b.due_ts)}</td><td>{BAR_STATUS[b.status]}</td>
          </tr>
        ))}
      </tbody>
    </table>
    {fold.toggle}
    </>
  );
}

function runBars(r: ScheduleRun): GBar[] {
  return r.items.map((i) => ({
    machine: i.machine_id, start: ms(i.start), end: ms(i.end), kind: "plan", product: i.product,
    tip: `${i.wo_id} (제품 ${i.product})\n${formatShort(i.start)} ~ ${formatShort(i.end)}${i.setup ? "\n셋업 포함" : ""}`,
  }));
}

function RunCompare({ d }: { d: Gantt }) {
  const [after, before] = d.runs;
  if (!after) return <section className="card"><h2>재스케줄 전후</h2><p className="sub">아직 다시 계획한 적이 없습니다.</p></section>;
  const all = [...(before?.items ?? []), ...after.items];
  const from = Math.min(...all.map((i) => ms(i.start)), ms(after.ts));
  const to = Math.max(...all.map((i) => ms(i.end)), from + 3600_000);
  return (
    <section className="card">
      <h2>재스케줄 전후 <span className="sub">아직 설비에 보내지 않은 작업지시만 다시 계획합니다</span></h2>
      <table>
        <thead><tr><th></th><th>공장 시각</th><th>이유</th><th>다시 계획한 작업</th><th>예상 납기 지연 합</th><th>예상 셋업 합</th></tr></thead>
        <tbody>
          {[["전", before], ["후", after]].map(([label, r]) => r && typeof r !== "string" ? (
            <tr key={label as string}>
              <td>{label as string}</td><td>{formatFactoryTime(r.ts)}</td><td>{triggerText(r.trigger)}</td><td>{r.n_ops}개</td>
              <td>{(r.tardy_min / 60).toFixed(1)}시간</td><td>{(r.setup_min / 60).toFixed(1)}시간</td>
            </tr>
          ) : null)}
        </tbody>
      </table>
      <p className="sub">예상 납기 지연은 안전 여유(설정 scheduling.due_margin_hours)만큼 납기를 앞당겨 센 값입니다.</p>
      {before && <><h3>전</h3><GanttChart machines={d.machines} bars={runBars(before)} from={from} to={to} split={false} /></>}
      <h3>후</h3>
      <GanttChart machines={d.machines} bars={runBars(after)} from={from} to={to} split={false} />
    </section>
  );
}
