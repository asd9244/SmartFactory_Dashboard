import { useEffect, useRef, useState } from "react";
import { api, type MachineInfo, type Point, type SensorLimit, type SimSettings } from "./api";
import { useFold } from "./Fold";
import { SensorChart } from "./SensorChart";
import { formatFactoryTime } from "./time";
import { usePoll } from "./usePoll";

const POLL_MS = 1000;   // 차트 갱신 주기(현실 시간)
const WINDOW = 480;     // 차트에 보이는 최근 점 수 = 공장 시간 8시간

export function SensorPage({ machines, sim }: { machines: MachineInfo[]; sim?: SimSettings }) {
  const [machineId, setMachineId] = useState<string | undefined>(machines[0]?.id);
  const [metric, setMetric] = useState<string | undefined>(machines[0]?.sensors[0]?.metric);
  const [points, setPoints] = useState<Point[]>([]);
  const [error, setError] = useState<string>();
  const [showTable, setShowTable] = useState(false);
  const lastTs = useRef<string>();

  const chooseMachine = (id: string) => {
    setMachineId(id);
    setMetric(machines.find((m) => m.id === id)?.sensors[0]?.metric);
  };

  // 처음엔 최근 WINDOW개, 그 뒤로는 마지막 시각 이후 새 값만 가져온다
  useEffect(() => {
    if (!machineId || !metric) return;
    let alive = true;
    lastTs.current = undefined;
    setPoints([]);
    const tick = async () => {
      try {
        const fresh = await api.sensors(machineId, metric, lastTs.current, WINDOW);
        if (!alive) return;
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
  const tableFold = useFold(points.slice(-30).reverse());
  // 설비를 바꾼 직후 이전 설비의 기준이 잠깐 보이지 않게, 받은 값에 설비를 붙여 둔다
  const limits = usePoll(() => api.sensorLimits(machineId!).then((d) => ({ id: machineId, d })), 60000, [machineId]);
  const limit = limits.data && limits.data.id === machineId ? limits.data.d.find((l) => l.metric === metric) : undefined;

  return (
    <>
      {error && <p className="error">연결 문제: {error}</p>}

      <section className="card">
        <div className="filters">
          <label>
            설비{" "}
            <select value={machineId} onChange={(e) => chooseMachine(e.target.value)}>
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
          {metric === "diameter"
            ? "검사한 제품마다 1건씩 들어옵니다. 공차를 벗어나면 불합격입니다."
            : "가공 중에만 공장 시간 1분마다 값이 들어옵니다. 셋업·대기·정지 중에는 비어 있습니다."}
          {sim && ` 교대 인수인계(${handoverText(sim)})에는 설비가 멈춥니다.`}
        </p>

        {showTable ? (<>
          <table>
            <thead><tr><th>공장 시각</th><th>{sensor?.label} ({sensor?.unit})</th></tr></thead>
            <tbody>
              {tableFold.shown.map((p) => (
                <tr key={p.ts}><td>{formatFactoryTime(p.ts)}</td><td>{p.value.toFixed(2)}</td></tr>
              ))}
            </tbody>
          </table>
          {tableFold.toggle}
        </>) : (
          sensor && <SensorChart points={points} label={sensor.label} unit={sensor.unit} />
        )}
      </section>

      {limit && sensor && <LimitCard machineId={machineId!} limit={limit} />}
    </>
  );
}

// 이 센서의 경보 기준: 시스템(예지보전 모델)이 실제로 쓰는 값. 제품마다 평소 값이 달라 기준도 제품별이다
function LimitCard({ machineId, limit: l }: { machineId: string; limit: SensorLimit }) {
  const f = (v: number | null, d = 2) => (v === null ? "—" : v.toFixed(d));
  const u = l.unit;
  const isDiameter = l.metric === "diameter";
  const worn = l.products.some((p) => p.usual_worn !== null);
  return (
    <section className="card">
      <h2>{machineId} {l.label}: 언제 문제인가</h2>
      {isDiameter ? (
        <p className="sub">검사기는 제품마다 외경을 재서 합격 범위를 벗어나면 불합격(폐기)으로 판정합니다.</p>
      ) : l.margin === null ? (
        <p className="sub">예지보전 모델이 없어 기준을 보여 줄 수 없습니다.</p>
      ) : (
        <p className="sub">
          가공 1시간 평균이 <b>주의 기준</b>(제품별 평소 값 + {l.margin.toFixed(3)}{u})을 넘는 상태가 가공 <b>{l.hours}시간 연속</b>이면
          설비 상세 화면에 <b>주의</b>가 뜹니다. 평소 값은 지금 만드는 제품, 공구를 바꾼 뒤 가공한 개수, 얼마나 오래 돌아 데워졌는지에 따라
          달라지므로, 숫자 하나로 정하지 않고 지난 정상 기록에서 배운 값을 씁니다. 미만 쪽(값이 낮아지는 것)은 문제로 보지 않습니다.
        </p>
      )}
      <table>
        <thead>
          <tr>
            <th>제품</th>
            {isDiameter ? <><th className="num">기준 외경 ({u})</th><th className="num">합격 범위 ({u})</th></> : <>
              <th className="num">평소 값 ({u})</th>
              {worn && <th className="num">공구 교체 직전 평소 값</th>}
              <th className="num">주의 기준 ({u})</th>
            </>}
          </tr>
        </thead>
        <tbody>
          {l.products.map((p) => (
            <tr key={p.product}>
              <td>{p.product}</td>
              {isDiameter ? <>
                <td className="num">{f(p.usual)}</td><td className="num">{f(p.low, 3)} ~ {f(p.high, 3)}</td>
              </> : <>
                <td className="num">{f(p.usual)}</td>
                {worn && <td className="num">{f(p.usual_worn)}</td>}
                <td className="num"><b>{f(p.caution)}</b> 넘으면</td>
              </>}
            </tr>
          ))}
        </tbody>
      </table>
      {!isDiameter && l.margin !== null && (
        <p className="sub" style={{ marginTop: 10 }}>
          평소 값 = 그 제품만 충분히 오래 돌려 데워진 상태, 새 공구 기준.
          {worn && " 공구가 닳으면 평소 값도 같이 오르고 주의 기준도 같이 올라갑니다(공구 마모로는 주의가 뜨지 않음)."}
          {l.raw_limit !== null && ` 참고: 제품을 가리지 않는 단순 상한은 ${l.raw_limit.toFixed(2)}${u}입니다(비교용, 설비 상세의 "비교 기준").`}
        </p>
      )}
      <h3>이 센서에 나타나는 조짐</h3>
      <ul className="reason">
        {l.signs.map((t, i) => <li key={i}>{t}</li>)}
      </ul>
    </section>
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
