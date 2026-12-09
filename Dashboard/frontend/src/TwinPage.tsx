import { useEffect, useRef, useState } from "react";
import { api, type TwinJob, type TwinOptions, type TwinResult } from "./api";
import { formatMD } from "./time";
import { TwinReplay } from "./TwinReplay";

// 디지털 트윈 실험(6일차, 결정 0025): 지금 공장을 복사해 조건 하나를 바꾸고 미래 N일을 돌려 현재 조건과 나란히 비교
export function TwinPage() {
  const [opts, setOpts] = useState<TwinOptions>();
  const [cond, setCond] = useState("");
  const [days, setDays] = useState(3);
  const [job, setJob] = useState<TwinJob | null>(null);
  const [err, setErr] = useState<string>();
  const timer = useRef<number>();

  const poll = () => {
    api.twinLatest().then((j) => {
      setJob(j);
      window.clearTimeout(timer.current);
      if (j && (j.status !== "done" && j.status !== "error")) timer.current = window.setTimeout(poll, 700);
    }).catch((e) => setErr(String(e)));
  };

  useEffect(() => {
    api.twinOptions().then((o) => {
      setOpts(o);
      setCond(o.conditions[0]?.id ?? "");
      if (!o.days_options.includes(3)) setDays(o.days_options[0]);
    }).catch((e) => setErr(String(e)));
    poll();
    return () => window.clearTimeout(timer.current);
  }, []);

  const running = !!job && job.status !== "done" && job.status !== "error";
  const start = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr(undefined);
    try {
      await api.twinRun(cond, days);
      poll();
    } catch (x) {
      setErr(x instanceof Error ? x.message : String(x));
    }
  };

  return (
    <>
      <section className="card">
        <h2>실험 조건</h2>
        <p className="sub">
          지금 공장 상태(설비 마모, 대기 중인 작업, 재공, 미완료 주문)를 복사해서, 조건 하나만 바꾼 공장과 그대로 둔 공장을
          미래 N일 동안 최대 속도로 돌립니다. 두 공장은 같은 난수(시드)를 써서 차이가 조건에서만 나오게 합니다.
          실제 공장에는 아무 영향이 없고, 결과는 저장하지 않습니다.
        </p>
        <form className="control" onSubmit={start}>
          <label>바꿀 조건
            <select value={cond} onChange={(e) => setCond(e.target.value)}>
              {opts?.conditions.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
            </select>
          </label>
          <label>기간
            <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
              {opts?.days_options.map((d) => <option key={d} value={d}>{d}일</option>)}
            </select>
          </label>
          <button className="primary" type="submit" disabled={running || !cond}>실험 시작</button>
        </form>
        {opts && <p className="sub" style={{ marginTop: 8 }}>
          현재 조건: 설비 {opts.baseline.machines}대 · 보전 {opts.baseline.policy} · 작업 순서 {opts.baseline.scheduling}
        </p>}
        {err && <p className="notice error" role="status">{err}</p>}
      </section>
      {job && <JobView job={job} />}
    </>
  );
}

const STEP: Record<TwinJob["status"], string> = {
  queued: "준비 중", snapshot: "지금 공장 상태를 복사하는 중(공장을 막 켰으면 준비될 때까지 1분쯤 기다립니다)", running: "미래를 돌리는 중", done: "끝", error: "실패",
};

function JobView({ job }: { job: TwinJob }) {
  const b = job.baseline, v = job.variant;
  return (
    <section className="card">
      <h2>결과 <span>{job.days}일 · {job.snapshot_ts ? `${formatMD(job.snapshot_ts)} 상태에서 시작` : ""}</span></h2>
      {job.status !== "done" && (
        <p className={job.status === "error" ? "error" : "muted"} role="status">
          {STEP[job.status]}
          {job.status === "running" && <> <span className="meter" style={{ marginLeft: 8 }}>
            <span style={{ width: `${Math.round(job.progress * 100)}%` }} /></span> {Math.round(job.progress * 100)}%</>}
          {job.error && <> — {job.error}</>}
        </p>
      )}
      {b && v && <Compare b={b} v={v} />}
      {job.status === "done" && b && v && <TwinReplay jobId={job.id} labels={["현재 조건", v.condition.label]} />}
    </section>
  );
}

const pct = (x: number | null) => (x == null ? "—" : `${(x * 100).toFixed(1)}%`);

// 지표마다: 값, 좋아지는 방향(+1 = 클수록 좋음)
const ROWS: { label: string; help: string; get: (r: TwinResult) => number | null; fmt: (x: number | null) => string;
  better: 1 | -1; pp?: boolean }[] = [
  { label: "양품 수(처리량)", help: "최종 검사에서 합격한 제품 수", get: (r) => r.good, fmt: (x) => (x == null ? "—" : `${x}개`), better: 1 },
  { label: "납기 준수율", help: "기간 안에 출하한 주문 중 납기 안에 출하한 비율(메인 화면과 같은 정의)",
    get: (r) => r.on_time_rate, fmt: pct, better: 1, pp: true },
  { label: "평균 OEE", help: "검사 설비를 뺀 설비 평균(가동률 × 성능 × 품질)", get: (r) => r.oee_avg, fmt: pct, better: 1, pp: true },
  { label: "출하 주문", help: "기간 안에 출하한 주문 수", get: (r) => r.shipped_orders, fmt: (x) => (x == null ? "—" : `${x}건`), better: 1 },
  { label: "고장 정지", help: "수리에 쓴 시간 합(고장 횟수)", get: (r) => r.breakdown_h, fmt: (x) => (x == null ? "—" : `${x.toFixed(1)}시간`), better: -1 },
  { label: "계획 보전", help: "계획 보전에 쓴 시간 합", get: (r) => r.maint_h, fmt: (x) => (x == null ? "—" : `${x.toFixed(1)}시간`), better: -1 },
];

function Compare({ b, v }: { b: TwinResult; v: TwinResult }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>지표</th>
            <th className="num">현재 조건</th>
            <th className="num">{v.condition.label}</th>
            <th className="num">차이</th>
          </tr>
        </thead>
        <tbody>
          {ROWS.map((row) => {
            const x = row.get(b), y = row.get(v);
            const d = x == null || y == null ? null : y - x;
            const tone = d != null && d * row.better < -1e-9 ? "risk-text" : "";   // 나빠진 것만 주황
            const ds = d == null ? "—" : row.pp ? `${d >= 0 ? "+" : ""}${(d * 100).toFixed(1)}%p`
              : `${d >= 0 ? "+" : ""}${Number.isInteger(d) ? d : d.toFixed(1)}`;
            return (
              <tr key={row.label}>
                <td>{row.label}<div className="small muted">{row.help}</div></td>
                <td className="num">{row.fmt(x)}{row.label === "고장 정지" && <span className="small muted"> ({b.breakdowns}회)</span>}</td>
                <td className="num">{row.fmt(y)}{row.label === "고장 정지" && <span className="small muted"> ({v.breakdowns}회)</span>}</td>
                <td className={`num strong ${tone}`}>{ds}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="small muted" style={{ marginTop: 10 }}>
        납기 준수율은 출하한 주문만 셉니다. 출하가 줄면 비율이 그대로여도 나빠진 것이니 출하 주문과 같이 보세요.
        주황은 현재 조건보다 나빠진 것입니다. 하루 실험은 우연의 영향이 커서 3일·7일로 같이 보기를 권합니다.
      </p>
    </div>
  );
}
