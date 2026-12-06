import { api, type Oee } from "./api";
import { CAUSE, STATES, pct, stateInfo } from "./labels";
import { formatShort } from "./time";
import { usePoll } from "./usePoll";

const POLL_MS = 2000;
const HOURS = 24;

// 설비 현황: 지금 상태 + 최근 24시간(공장 시간) OEE
export function StatusPage() {
  const status = usePoll(() => api.machineStatus(), POLL_MS);
  const oee = usePoll(() => api.oee(HOURS), POLL_MS);
  const byId = new Map((oee.data ?? []).map((o) => [o.machine_id, o]));
  const win = oee.data?.[0];
  const error = status.error ?? oee.error;

  return (
    <section className="card">
      <h2>설비 현황</h2>
      <p className="sub">
        OEE = 가동률 × 성능 × 품질.
        {win && ` 최근 ${HOURS}시간(${formatShort(win.window_start)} ~ ${formatShort(win.window_end)}) 기준.`}
        {" "}인수인계는 계획 정지라서 가동률에서 뺍니다. 품질은 그 설비가 만든 제품 중 검사를 마친 것의 합격 비율입니다.
      </p>
      {error && <p className="error">연결 문제: {error}</p>}

      <Legend />
      <div className="table-wrap">
        <table className="status-table">
          <thead>
            <tr>
              <th>설비</th><th>지금 상태</th><th>현재 작업지시</th><th className="num">남은 지시</th>
              <th className="num">OEE</th><th className="num">가동률</th><th className="num">성능</th>
              <th className="num">품질</th><th className="num">대기 비율</th><th className="num">생산</th>
              <th className="bar-col">시간 구성 ({HOURS}시간)</th>
            </tr>
          </thead>
          <tbody>
            {(status.data ?? []).map((m) => {
              const o = byId.get(m.id);
              const st = stateInfo(m.state);
              return (
                <tr key={m.id}>
                  <td><strong>{m.id}</strong> <span className="muted">{m.process}</span></td>
                  <td>
                    <span className={`state${m.state === "BREAKDOWN" ? " alert" : ""}`}>
                      <i style={{ background: st.color }} aria-hidden />
                      {m.state === "BREAKDOWN" && <span aria-hidden>⚠</span>}{st.label}
                      {m.cause && m.state === "BREAKDOWN" ? ` (${CAUSE[m.cause] ?? m.cause})` : ""}
                    </span>
                    {m.since && <span className="muted small"> {formatShort(m.since)}부터</span>}
                  </td>
                  <td className="mono">{m.wo_id ?? "—"}</td>
                  <td className="num">{m.open_work_orders}</td>
                  <td className="num strong">{pct(o?.oee)}</td>
                  <td className="num">{pct(o?.availability)}</td>
                  <td className="num">{pct(o?.performance)}</td>
                  <td className="num" title={o ? `양품 ${o.good} / 검사 ${o.inspected}` : ""}>{pct(o?.quality)}</td>
                  <td className="num">{pct(o?.idle_share)}</td>
                  <td className="num">{o?.produced ?? "—"}</td>
                  <td className="bar-col">{o && <TimeBar o={o} />}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="sub">대기는 일감이 없거나 앞 공정을 기다리는 시간입니다. 병목이 아닌 설비는 대기가 많은 게 정상입니다.</p>
    </section>
  );
}

function Legend() {
  return (
    <ul className="legend" aria-label="시간 구성 범례">
      {STATES.filter((s) => s.key !== "OFF").map((s) => (
        <li key={s.key}><i style={{ background: s.color }} aria-hidden />{s.label}</li>
      ))}
    </ul>
  );
}

// 하나의 전체(24시간)를 상태별로 나눈 가로 막대
function TimeBar({ o }: { o: Oee }) {
  const total = Object.values(o.minutes).reduce((a, b) => a + b, 0);
  if (total <= 0) return null;
  const parts = STATES.filter((s) => (o.minutes[s.key] ?? 0) > 0);
  const tip = parts.map((s) => `${s.label} ${Math.round(o.minutes[s.key])}분`).join(" · ");
  return (
    <div className="timebar" role="img" aria-label={`${o.machine_id} 시간 구성: ${tip}`} title={tip}>
      {parts.map((s) => (
        <span key={s.key} style={{ flexGrow: o.minutes[s.key], background: s.color }}
              title={`${s.label} ${Math.round(o.minutes[s.key])}분 (${pct(o.minutes[s.key] / total)})`} />
      ))}
    </div>
  );
}
