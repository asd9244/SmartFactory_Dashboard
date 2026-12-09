import { useState } from "react";
import { api, type MachineLive, type MachineStatus, type Order } from "./api";
import { useFold } from "./Fold";
import { CAUSE, pct, stateInfo } from "./labels";
import { href } from "./route";
import { formatShort } from "./time";
import { usePoll } from "./usePoll";

const WINDOWS = [{ hours: 168, label: "최근 7일" }, { hours: 24, label: "최근 24시간" }];
const POLL_MS = 3000;

// 메인: 계획 대비 달성률, 불량률, 납기 준수율, 지연 예상 주문, 설비 상태 지도와 병목, 설비별 OEE
export function MainPage({ live }: { live?: MachineStatus[] }) {
  const [hours, setHours] = useState(168);   // 기본 7일(결정 0018): 24시간은 LOT 단위라 달성률이 크게 흔들린다
  const summary = usePoll(() => api.summary(hours), POLL_MS, [hours]);
  const oee = usePoll(() => api.oee(hours), POLL_MS, [hours]);
  const s = summary.data;
  const error = summary.error ?? oee.error;
  const lateCount = s?.late_orders.length ?? 0;

  return (
    <>
      <div className="filters">
        <div className="seg" role="group" aria-label="기간">
          {WINDOWS.map((w) => (
            <button key={w.hours} className={hours === w.hours ? "active" : ""} aria-pressed={hours === w.hours}
                    onClick={() => setHours(w.hours)}>{w.label}</button>
          ))}
        </div>
        {s && <span className="sub">{formatShort(s.window_start)} ~ {formatShort(s.window_end)} (공장 시각)</span>}
      </div>
      {error && <p className="error">연결 문제: {error}</p>}

      <div className="tiles">
        <Tile label="계획 대비 달성률" value={pct(s?.achievement)}
              detail={s ? `양품 ${s.good} / 계획 ${s.planned}개` : ""} />
        <Tile label="불량률" value={pct(s?.defect_rate)}
              detail={s ? `불합격 ${s.inspected - s.good} / 검사 ${s.inspected}개` : ""} />
        <Tile label="납기 준수율" value={pct(s?.on_time_rate)}
              detail={s ? `납기 안 출하 ${s.on_time} / 출하 ${s.shipped}건` : ""} />
        <Tile label="지연 예상 주문" value={s ? `${lateCount}건` : "—"} alert={lateCount > 0}
              detail="출하 전 주문 중 예상 완료가 납기보다 늦은 것" />
      </div>

      <section className="card">
        <h2>설비 상태 지도
          {s?.bottleneck && <span className="sub">현재 병목: <strong>{s.bottleneck}</strong></span>}
        </h2>
        <p className="sub">
          제품은 왼쪽에서 오른쪽으로 갑니다. 병목 = 남은 작업 시간(대기열의 가공·셋업 + 남은 수리)이 가장 긴 설비.
        </p>
        <FlowMap machines={s?.machines ?? []} live={live} bottleneck={s?.bottleneck ?? null} />
      </section>

      <section className="card">
        <h2>지연 예상 주문 <span className="sub">{lateCount}건</span></h2>
        <p className="sub">예상 완료 = 남은 작업을 지금 배정된 설비 대기열에 줄 세워 계산한 마지막 검사 완료 시각. 고장 수리 시간은 원인별 평균으로 봅니다.</p>
        {lateCount === 0 ? <p className="sub">납기를 넘길 것으로 보이는 주문이 없습니다.</p> : <OrderTable orders={s!.late_orders} />}
      </section>

      <section className="card">
        <h2>설비별 OEE <span className="sub">가동률 × 성능 × 품질</span></h2>
        <div className="table-wrap">
          <table>
            <thead><tr><th>설비</th><th className="num">OEE</th><th className="num">가동률</th><th className="num">성능</th>
              <th className="num">품질</th><th className="num">고장 정지</th></tr></thead>
            <tbody>
              {(oee.data ?? []).map((o) => (
                <tr key={o.machine_id}>
                  <td><strong>{o.machine_id}</strong> <span className="muted">{o.process}</span></td>
                  <td className="num strong">{pct(o.oee)}</td>
                  <td className="num">{pct(o.availability)}</td>
                  <td className="num">{pct(o.performance)}</td>
                  <td className="num">{pct(o.quality)}</td>
                  <td className="num">{o.minutes.BREAKDOWN ? `${(o.minutes.BREAKDOWN / 60).toFixed(1)}시간` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

function Tile({ label, value, detail, alert }: { label: string; value: string; detail?: string; alert?: boolean }) {
  return (
    <div className="tile">
      <span className="label">{alert && <span className="dot stop" />}{label}</span>
      <div className={`value${alert ? " alert" : ""}`}>{value}</div>
      {detail && <div className="detail">{detail}</div>}
    </div>
  );
}

function FlowMap({ machines, live, bottleneck }: { machines: MachineLive[]; live?: MachineStatus[]; bottleneck: string | null }) {
  const liveById = new Map((live ?? []).map((m) => [m.id, m]));
  const processes = [...new Set(machines.map((m) => m.process))];
  return (
    <div className="mflow">
      {processes.map((p) => (
        <div className="col" key={p}>
          <h3>{p}</h3>
          {machines.filter((m) => m.process === p).map((m) => {
            const l = liveById.get(m.id);          // 상태는 WebSocket으로 받은 최신 값
            const state = l?.state ?? m.state;
            const cause = l?.cause ?? m.cause;
            const st = stateInfo(state);
            const down = state === "BREAKDOWN";
            return (
              <div key={m.id} className={`mbox${down ? " down" : ""}${m.id === bottleneck ? " neck" : ""}`}>
                <div className="top">
                  <strong>{m.id}</strong>
                  {m.id === bottleneck && <span className="tag plain">병목</span>}
                </div>
                <div className={down ? "alert" : ""}>
                  <span className="state"><i style={{ background: st.color }} aria-hidden />
                    {st.label}{down && cause ? ` (${CAUSE[cause] ?? cause})` : ""}</span>
                </div>
                {down && m.repair_until && <div className="row"><span>수리 예상</span><span>{formatShort(m.repair_until)}까지</span></div>}
                <div className="row"><span>남은 지시</span><span>{l?.open_work_orders ?? m.queue}건</span></div>
                <div className="row"><span>남은 작업</span><span>{m.backlog_hours.toFixed(1)}시간</span></div>
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}

export function OrderTable({ orders }: { orders: Order[] }) {
  const fold = useFold(orders);
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr><th>주문</th><th>고객</th><th>제품</th><th className="num">수량</th><th>납기</th><th>예상 완료</th>
            <th className="num">여유</th><th>늦는 이유</th></tr>
        </thead>
        <tbody>
          {fold.shown.map((o) => (
            <tr key={o.order_id}>
              <td className="mono"><a href={href("flow", "order", o.order_id)}>{o.order_id}</a></td>
              <td>{o.customer}</td>
              <td>{o.product}</td>
              <td className="num">{o.qty}</td>
              <td>{formatShort(o.due_ts)}</td>
              <td>{o.predicted_end ? formatShort(o.predicted_end) : "—"}</td>
              <td className="num"><Margin hours={o.margin_hours} /></td>
              <td>{o.wait ? `${o.wait.text} (${o.wait.hours.toFixed(1)}시간)` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {fold.toggle}
    </div>
  );
}

export function Margin({ hours }: { hours: number | null }) {
  if (hours === null) return <>—</>;
  return hours < 0 ? <span className="late">{(-hours).toFixed(1)}시간 늦음</span>
    : <span className="ok">{hours.toFixed(1)}시간</span>;
}
