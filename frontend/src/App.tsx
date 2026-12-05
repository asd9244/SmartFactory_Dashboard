import { useEffect, useRef, useState } from "react";
import { api, type Clock, type MachineInfo, type Point, type SimSettings } from "./api";
import { SensorChart } from "./SensorChart";
import { SpeedControl } from "./SpeedControl";
import { formatFactoryTime } from "./time";

const POLL_MS = 1000;   // 화면 갱신 주기(현실 시간)
const WINDOW = 480;     // 차트에 보이는 최근 점 수 = 공장 시간 8시간

export default function App() {
  const [machines, setMachines] = useState<MachineInfo[]>([]);
  const [machineId, setMachineId] = useState<string>();
  const [metric, setMetric] = useState<string>();
  const [points, setPoints] = useState<Point[]>([]);
  const [clock, setClock] = useState<Clock>();
  const [error, setError] = useState<string>();
  const [showTable, setShowTable] = useState(false);
  const [sim, setSim] = useState<SimSettings>();
  const lastTs = useRef<string>();

  useEffect(() => {
    api.machines().then((ms) => {
      setMachines(ms);
      setMachineId(ms[0]?.id);
      setMetric(ms[0]?.sensors[0]?.metric);
    }).catch((e) => setError(String(e)));
    api.sim().then(setSim).catch((e) => setError(String(e)));
  }, []);

  // 처음엔 최근 WINDOW개, 그 뒤로는 마지막 시각 이후 새 값만 가져온다
  useEffect(() => {
    if (!machineId || !metric) return;
    let alive = true;
    lastTs.current = undefined;
    setPoints([]);
    const tick = async () => {
      try {
        const [c, fresh] = await Promise.all([
          api.clock().catch(() => undefined),
          api.sensors(machineId, metric, lastTs.current, WINDOW),
        ]);
        if (!alive) return;
        setClock(c);
        setError(undefined);
        if (fresh.length) {
          lastTs.current = fresh[fresh.length - 1].ts;
          setPoints((prev) => [...prev, ...fresh].slice(-WINDOW));
        }
      } catch (e) {
        if (alive) setError(String(e));
      }
    };
    tick();
    const id = setInterval(tick, POLL_MS);
    return () => { alive = false; clearInterval(id); };
  }, [machineId, metric]);

  const machine = machines.find((m) => m.id === machineId);
  const sensor = machine?.sensors.find((s) => s.metric === metric);
  const latest = points[points.length - 1];

  return (
    <div className="viz-root">
      <header>
        <h1>스마트팩토리 대시보드</h1>
        <div className="clock" aria-live="polite">
          <span className="label">공장 시각</span>
          <strong>{clock ? formatFactoryTime(clock.factory_ts) : "—"}</strong>
          <SpeedControl options={sim?.speed_options ?? []} current={clock?.speed} />
        </div>
      </header>

      {error && <p className="error">연결 문제: {error}</p>}

      <section className="card">
        <div className="filters">
          <label>
            설비{" "}
            <select value={machineId} onChange={(e) => setMachineId(e.target.value)}>
              {machines.map((m) => <option key={m.id} value={m.id}>{m.id} ({m.process})</option>)}
            </select>
          </label>
          <div className="tabs" role="tablist">
            {machine?.sensors.map((s) => (
              <button key={s.metric} role="tab" aria-selected={s.metric === metric}
                      className={s.metric === metric ? "active" : ""} onClick={() => setMetric(s.metric)}>
                {s.label}
              </button>
            ))}
          </div>
          <button className="link" onClick={() => setShowTable((v) => !v)}>
            {showTable ? "차트로 보기" : "표로 보기"}
          </button>
        </div>

        <h2>
          {machineId} {sensor?.label} <span className="unit">({sensor?.unit})</span>
          {latest && <span className="latest">최근 {latest.value.toFixed(2)} {sensor?.unit}</span>}
        </h2>
        <p className="sub">
          가동 중에만 공장 시간 1분마다 값이 들어옵니다.
          {sim && ` 교대 인수인계(${handoverText(sim)})에는 설비가 멈춰서 비어 있습니다.`}
        </p>

        {showTable ? (
          <table>
            <thead><tr><th>공장 시각</th><th>{sensor?.label} ({sensor?.unit})</th></tr></thead>
            <tbody>
              {points.slice(-30).reverse().map((p) => (
                <tr key={p.ts}><td>{formatFactoryTime(p.ts)}</td><td>{p.value.toFixed(2)}</td></tr>
              ))}
            </tbody>
          </table>
        ) : (
          sensor && <SensorChart points={points} label={sensor.label} unit={sensor.unit} />
        )}
      </section>
    </div>
  );
}

// 교대 시작부터 handover_min분 동안이 인수인계(정지) 시간이다
function handoverText(sim: SimSettings): string {
  const add = (hhmm: string, min: number) => {
    const [h, m] = hhmm.split(":").map(Number);
    const t = (h * 60 + m + min) % 1440;
    return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`;
  };
  return sim.shifts.map((s) => `${s.start}~${add(s.start, sim.handover_min)}`).join(", ");
}
