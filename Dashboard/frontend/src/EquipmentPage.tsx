import { useEffect, useRef, useState } from "react";
import { api, type MachineInfo, type MachineStatus, type Point } from "./api";
import { useFold } from "./Fold";
import { CAUSE, LEVELS, MAINT_KINDS, stateInfo } from "./labels";
import { SensorChart } from "./SensorChart";
import { formatFactoryTime } from "./time";
import { usePoll } from "./usePoll";

const RANGES = [{ hours: 168, label: "최근 7일" }, { hours: 720, label: "최근 30일" }];
const SENSOR_WINDOW = 480;   // 실시간 센서 차트: 최근 480점 = 가공 8시간

// 설비 상세(4일차): 실시간 센서 차트, 이상 점수와 RUL, 고장 근거, 알람 이력, MTBF·MTTR, 계획 보전
export function EquipmentPage({ machines, live }: { machines: MachineInfo[]; live?: MachineStatus[] }) {
  const watchable = machines.filter((m) => m.sensors.some((s) => s.metric !== "diameter"));
  const [machineId, setMachineId] = useState(watchable.find((m) => m.id === "M-01")?.id ?? watchable[0]?.id);
  const [hours, setHours] = useState(168);
  const [showTable, setShowTable] = useState(false);
  const [msg, setMsg] = useState<string>();
  const machine = machines.find((m) => m.id === machineId);
  const pdm = usePoll(() => api.pdm(), 3000);
  const hist = usePoll(() => api.pdmHistory(machineId!, hours), 5000, [machineId, hours]);
  const alarms = usePoll(() => api.alarms(machineId!, 60), 5000, [machineId]);
  const rel = usePoll(() => api.reliability(machineId!, hours / 24), 10000, [machineId, hours]);
  const now = pdm.data?.machines.find((m) => m.machine_id === machineId);
  const state = live?.find((m) => m.id === machineId);
  const st = stateInfo(state?.state);
  const lv = LEVELS[now?.level ?? 0];
  const maint = machine ? MAINT_KINDS[machine.process] : undefined;
  const error = pdm.error ?? hist.error ?? alarms.error ?? rel.error;
  const scorePoints: Point[] = (hist.data ?? []).map((p) => ({ ts: p.ts, value: p.score }));
  const histFold = useFold((hist.data ?? []).slice(-24).reverse());
  const alarmFold = useFold((alarms.data ?? []).slice(0, 50));

  const doMaintain = async () => {
    if (!machineId || !maint) return;
    setMsg(undefined);
    try {
      await api.maintain(machineId, maint.kind);
      setMsg(`${machineId} ${maint.label} 명령을 보냈습니다. 지금 깎는 제품을 마치면 상태가 "계획 보전"으로 바뀝니다.`);
    } catch (e) {
      setMsg(`보내지 못했습니다: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  return (
    <>
      <div className="filters">
        <label>
          설비{" "}
          <select value={machineId} onChange={(e) => { setMachineId(e.target.value); setMsg(undefined); }}>
            {watchable.map((m) => <option key={m.id} value={m.id}>{m.id} ({m.process})</option>)}
          </select>
        </label>
        <div className="seg" role="group" aria-label="기간">
          {RANGES.map((r) => (
            <button key={r.hours} className={hours === r.hours ? "active" : ""} aria-pressed={hours === r.hours}
                    onClick={() => setHours(r.hours)}>{r.label}</button>
          ))}
        </div>
      </div>
      {error && <p className="error">연결 문제: {error}</p>}
      {pdm.data && !pdm.data.enabled && (
        <p className="error">예지보전 모델이 없습니다(과거 데이터를 만들지 않았거나 학습 전). 이상 점수와 RUL은 비어 있습니다.</p>
      )}

      <div className="tiles">
        <div className="tile">
          <span className="label">지금 상태</span>
          <span className="value"><span className="dot" style={{ background: st.color }} aria-hidden /> {st.label}</span>
          <div className="detail">{state?.state === "BREAKDOWN" && state.cause ? CAUSE[state.cause] ?? state.cause : " "}</div>
        </div>
        <div className="tile">
          <span className="label">예지보전 경보</span>
          <span className="value"><span style={{ color: lv.color }} aria-hidden>{lv.icon}</span> {now ? now.level_text : "—"}</span>
          <div className="detail">{now?.ts ? `${formatFactoryTime(now.ts)} 기준(가공 1시간 단위)` : ""}</div>
        </div>
        <div className="tile">
          <span className="label">이상 점수</span>
          <span className="value">{now?.score != null ? now.score.toFixed(2) : "—"}</span>
          <div className="detail">잔차 ÷ 주의 기준. 1을 넘으면 주의 기준 초과</div>
        </div>
        <div className="tile">
          <span className="label">RUL (남은 수명)</span>
          <span className="value">{now?.rul_run_h != null ? `${now.rul_run_h.toFixed(0)}h` : "—"}</span>
          <div className="detail">
            {now?.rul_run_h != null ? `가공 시간 기준. 공장 시간 약 ${now.rul_cal_h?.toFixed(0)}h`
              : now?.cause ? "조짐이 없어 계산하지 않음" : "이 설비는 RUL 대상 고장이 없음"}
          </div>
        </div>
        <div className="tile">
          <span className="label">MTBF</span>
          <span className="value">{rel.data?.mtbf_h != null ? `${rel.data.mtbf_h.toFixed(0)}h` : "—"}</span>
          <div className="detail">{rel.data ? `가공 ${rel.data.run_h.toFixed(0)}h / 고장 ${rel.data.failures}번` : ""}</div>
        </div>
        <div className="tile">
          <span className="label">MTTR</span>
          <span className="value">{rel.data?.mttr_h != null ? `${rel.data.mttr_h.toFixed(1)}h` : "—"}</span>
          <div className="detail">{rel.data ? `수리 ${rel.data.repair_h.toFixed(1)}h, 계획 보전 ${rel.data.maintenance}번` : ""}</div>
        </div>
      </div>

      <section className="card">
        <h2>고장 근거</h2>
        {now?.reason ? (
          <ul className="reason">
            <li>가장 벗어난 센서: {now.reason}</li>
            {now.rul_text && <li>{now.rul_text}{pdm.data?.warn_hours ? ` (가공 ${pdm.data.warn_hours}시간 이하면 경고)` : ""}</li>}
            <li className="sub">비교 기준(단순 임계값: 제품 구분 없는 고정 기준): {now.baseline_alarm ? "알람" : "알람 없음"}</li>
          </ul>
        ) : <p className="sub">아직 점수가 없습니다.</p>}
        {maint && (
          <div className="maint">
            <button onClick={doMaintain}>{maint.label} 실시</button>
            <span className="sub">{maint.help}</span>
            {msg && <p className="sub" role="status">{msg}</p>}
          </div>
        )}
      </section>

      <section className="card">
        <h2>
          이상 점수 <span className="sub">가공 1시간마다 1점. 점선 = 주의 기준(1.0)</span>
          <button className="link" onClick={() => setShowTable((v) => !v)}>{showTable ? "차트로 보기" : "표로 보기"}</button>
        </h2>
        <p className="sub">
          센서마다 "이 제품·이 공구 상태면 평소 이 정도"를 빼고 남은 값(잔차)을 주의 기준으로 나눈 것 중 가장 큰 값.
          주의 = 기준을 연속으로 넘음(진동 3시간, 냉각수 온도 2시간). 수리·보전 직후 3시간은 안정화 중이라 경보를 내지 않습니다.
        </p>
        {showTable ? (<>
          <table>
            <thead><tr><th>공장 시각</th><th>이상 점수</th><th>경보</th><th>RUL(가공h)</th></tr></thead>
            <tbody>
              {histFold.shown.map((p) => (
                <tr key={p.ts}><td>{formatFactoryTime(p.ts)}</td><td>{p.score.toFixed(2)}</td>
                  <td>{LEVELS[p.level].icon} {LEVELS[p.level].label}</td><td>{p.rul_run_h?.toFixed(0) ?? "—"}</td></tr>
              ))}
            </tbody>
          </table>
          {histFold.toggle}
        </>) : (
          <SensorChart points={scorePoints} label="이상 점수" unit="" refLine={{ value: 1, label: "주의 기준" }}
                       gapMs={6 * 3600_000} />
        )}
      </section>

      {machine && <LiveSensors machine={machine} />}

      <section className="card">
        <h2>알람 이력 <span className="sub">최근 60일, 최근 것부터</span></h2>
        {(alarms.data ?? []).length === 0 ? <p className="sub">없음</p> : (<>
          <table>
            <thead><tr><th>공장 시각</th><th>내용</th></tr></thead>
            <tbody>
              {alarmFold.shown.map((a, i) => (
                <tr key={`${a.ts}-${i}`}><td>{formatFactoryTime(a.ts)}</td><td>{a.text}</td></tr>
              ))}
            </tbody>
          </table>
          {alarmFold.toggle}
        </>)}
      </section>
    </>
  );
}

// 실시간 센서 차트: 처음엔 최근 SENSOR_WINDOW개, 그 뒤로는 새 값만
function LiveSensors({ machine }: { machine: MachineInfo }) {
  const sensors = machine.sensors.filter((s) => s.metric !== "diameter");
  const [metric, setMetric] = useState(sensors[0]?.metric);
  const [points, setPoints] = useState<Point[]>([]);
  const lastTs = useRef<string>();
  useEffect(() => { setMetric(sensors[0]?.metric); }, [machine.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!metric) return;
    let alive = true;
    lastTs.current = undefined;
    setPoints([]);
    const tick = async () => {
      try {
        const fresh = await api.sensors(machine.id, metric, lastTs.current, SENSOR_WINDOW);
        if (!alive || !fresh.length) return;
        lastTs.current = fresh[fresh.length - 1].ts;
        setPoints((prev) => [...prev, ...fresh].slice(-SENSOR_WINDOW));
      } catch { /* 다음 주기에 다시 */ }
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => { alive = false; clearInterval(id); };
  }, [machine.id, metric]);
  const sensor = sensors.find((s) => s.metric === metric);
  return (
    <section className="card">
      <h2>실시간 센서 <span className="sub">가공 중 1분마다 1점(원값)</span></h2>
      <div className="tabs" role="tablist">
        {sensors.map((s) => (
          <button key={s.metric} role="tab" aria-selected={s.metric === metric}
                  className={s.metric === metric ? "active" : ""} onClick={() => setMetric(s.metric)}>{s.label}</button>
        ))}
      </div>
      {sensor && <SensorChart points={points} label={sensor.label} unit={sensor.unit} />}
    </section>
  );
}
