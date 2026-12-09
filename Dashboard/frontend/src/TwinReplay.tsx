import { useEffect, useMemo, useRef, useState } from "react";
import { api, type TwinReplay as Replay, type TwinReplayJob } from "./api";
import { PRODUCT_COLOR, STATES, stateInfo } from "./labels";
import { formatMD } from "./time";

// 실험 다시 보기(결정 0027): 공장 2D 배치도 두 장(현재 조건 / 바꾼 조건)을 같은 공장 시각으로 함께 재생한다.
// LOT 위치는 서버가 준 경로(M 자재 대기, Q:공정 대기, R:설비 가공, S 출하 대기, X 출하)에서 지금 시각의 것을 고르고,
// 위치가 바뀌면 점이 미끄러지듯 옮겨 간다(CSS transition).

const SPEEDS = [
  { label: "1시간/초", v: 60 },
  { label: "4시간/초", v: 240 },
  { label: "12시간/초", v: 720 },
];
const COL_W = 160;      // 칸 너비: 자재 대기 | 공정 4개 | 출하 대기 | 출하
const QUEUE_H = 66;     // 공정 앞 대기 칸 높이(점 3줄)
const BOX_H = 44, BOX_GAP = 8;
const DOT = 20;         // 점 간격
const PER_ROW = 6;

// 지금 시각 t(분)에서 경로의 마지막 점
function at<T>(pts: [number, T][], t: number): [number, T] | null {
  let lo = 0, hi = pts.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (pts[mid][0] <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans < 0 ? null : pts[ans];
}

export function TwinReplay({ jobId, labels }: { jobId: string; labels: [string, string] }) {
  const [data, setData] = useState<TwinReplayJob>();
  const [err, setErr] = useState<string>();
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(240);
  const last = useRef<number>();

  useEffect(() => {
    setData(undefined); setT(0); setPlaying(false);
    api.twinReplay().then((d) => { if (d.id === jobId) setData(d); }).catch((e) => setErr(String(e)));
  }, [jobId]);

  const total = data ? Math.max(data.baseline.minutes, data.variant.minutes) : 0;
  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    last.current = undefined;
    const step = (now: number) => {
      const dt = last.current === undefined ? 0 : (now - last.current) / 1000;
      last.current = now;
      setT((x) => {
        const nx = Math.min(total, x + dt * speed);
        if (nx >= total) setPlaying(false);
        return nx;
      });
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [playing, speed, total]);

  if (err) return <p className="error">재생 자료를 받지 못했습니다: {err}</p>;
  if (!data) return <p className="muted">재생 자료를 불러오는 중…</p>;
  const startMs = new Date(data.baseline.start_ts).getTime();
  const day = Math.floor(t / 1440) + 1;

  return (
    <div className="replay">
      <h3>다시 보기: 공장 배치도</h3>
      <p className="sub">
        두 공장을 같은 공장 시각으로 함께 재생합니다. 네모는 설비(왼쪽 띠 색 = 상태), 동그라미는 LOT(글자 = 제품)입니다.
        LOT은 자재 대기 → 선반 → 밀링 → 연마 → 검사 → 출하 대기 → 출하로 옮겨 가고, 공정 위 칸은 그 공정 앞에서 기다리는 LOT입니다.
        점에 마우스를 올리면 LOT 번호가 보입니다.
      </p>
      <div className="filters replay-controls">
        <button className="secondary" onClick={() => { if (t >= total) setT(0); setPlaying(!playing); }}>
          {playing ? "❚❚ 멈춤" : t >= total ? "↺ 처음부터" : "▶ 재생"}
        </button>
        <div className="seg" role="group" aria-label="재생 속도">
          {SPEEDS.map((s) => (
            <button key={s.v} className={speed === s.v ? "active" : ""} aria-pressed={speed === s.v} onClick={() => setSpeed(s.v)}>{s.label}</button>
          ))}
        </div>
        <input type="range" min={0} max={total} step={10} value={t} aria-label="재생 위치"
               onChange={(e) => { setPlaying(false); setT(Number(e.target.value)); }} style={{ flex: 1, minWidth: 160 }} />
        <strong className="mono">{day}일차 · {formatMD(startMs + t * 60000)}</strong>
      </div>
      <Layout r={data.baseline} t={t} title={labels[0]} />
      <Layout r={data.variant} t={t} title={labels[1]} />
      <Legend />
    </div>
  );
}

type Pos = { x: number; y: number };

function Layout({ r, t, title }: { r: Replay; t: number; title: string }) {
  const procs = r.processes;
  const byProc = useMemo(() => {
    const m: Record<string, string[]> = {};
    r.machines.forEach((x) => (m[x.process] ??= []).push(x.id));
    return m;
  }, [r]);
  const maxBoxes = Math.max(...Object.values(byProc).map((v) => v.length));
  const top = 30;
  const boxTop = top + QUEUE_H + 10;
  const height = boxTop + maxBoxes * (BOX_H + BOX_GAP) + 4;
  const cols = ["M", ...procs, "S", "X"];
  const colX = (i: number) => i * COL_W;
  const boxPos: Record<string, Pos> = {};
  procs.forEach((p, i) => byProc[p]?.forEach((id, k) => (boxPos[id] = { x: colX(i + 1) + 8, y: boxTop + k * (BOX_H + BOX_GAP) })));

  // 지금 시각의 LOT 위치. 같은 칸에서는 먼저 들어온 LOT이 앞(왼쪽 위)
  const now = r.lots.map((l) => ({ l, p: at(l.path, t) })).filter((x) => x.p !== null) as
    { l: Replay["lots"][number]; p: [number, string] }[];
  const groups: Record<string, typeof now> = {};
  now.forEach((x) => (groups[x.p[1]] ??= []).push(x));
  Object.values(groups).forEach((g) => g.sort((a, b) => a.p[0] - b.p[0] || a.l.id.localeCompare(b.l.id)));
  const shipped = groups["X"]?.length ?? 0;
  const gi = Math.min(r.good_cum.length, Math.floor(t / r.bin_min));
  const good = gi > 0 ? r.good_cum[gi - 1] : 0;

  const dots: { id: string; product: string; pos: Pos; tip: string }[] = [];
  const hidden: Record<string, number> = {};
  for (const [key, g] of Object.entries(groups)) {
    if (key === "X") continue;
    g.forEach(({ l }, i) => {
      let pos: Pos | undefined;
      if (key.startsWith("R:")) {
        const b = boxPos[key.slice(2)];
        if (b) pos = { x: b.x + COL_W - 16 - 14 - i * 6, y: b.y + BOX_H / 2 };
      } else {
        const ci = key === "M" ? 0 : key === "S" ? cols.length - 2 : 1 + procs.indexOf(key.slice(2));
        const rows = key === "M" || key === "S" ? Math.floor((height - top) / DOT) : Math.floor(QUEUE_H / DOT);
        if (i >= rows * PER_ROW) { hidden[key] = (hidden[key] ?? 0) + 1; return; }
        pos = { x: colX(ci) + 18 + (i % PER_ROW) * DOT, y: top + 12 + Math.floor(i / PER_ROW) * DOT };
      }
      if (pos) dots.push({ id: l.id, product: l.product, pos, tip: `${l.id} (제품 ${l.product}, 주문 ${l.order_id})` });
    });
  }
  const qCount = (key: string) => groups[key]?.length ?? 0;

  return (
    <div className="replay-layout">
      <div className="replay-head">
        <strong>{title}</strong>
        <span className="muted small">누적 양품 {good.toLocaleString()}개 · 출하 LOT {shipped}개</span>
      </div>
      <svg viewBox={`0 0 ${cols.length * COL_W} ${height}`} role="img" aria-label={`${title} 공장 배치도`}>
        {cols.map((c, i) => {
          const label = c === "M" ? "자재 대기" : c === "S" ? "출하 대기" : c === "X" ? "출하" : c;
          const key = c === "M" || c === "S" || c === "X" ? c : `Q:${c}`;
          const n = c === "X" ? shipped : qCount(key);
          return (
            <g key={c}>
              <rect x={colX(i) + 4} y={top} width={COL_W - 8} height={(c === "M" || c === "S" || c === "X") ? height - top - 4 : QUEUE_H}
                    rx={6} className="replay-zone" />
              <text x={colX(i) + 8} y={18} className="replay-col">{label}</text>
              <text x={colX(i) + COL_W - 8} y={18} textAnchor="end" className="replay-count">
                {c === "X" ? `${n}` : n ? `대기 ${n}` : ""}{hidden[key] ? ` (+${hidden[key]} 안 보임)` : ""}
              </text>
              {i < cols.length - 1 && <text x={colX(i + 1)} y={top + QUEUE_H / 2 + 4} textAnchor="middle" className="replay-arrow">›</text>}
            </g>
          );
        })}
        {r.machines.map((m) => {
          const b = boxPos[m.id];
          if (!b) return null;
          const st = at(r.states[m.id] ?? [], t)?.[1] ?? "IDLE";
          const info = stateInfo(st);
          return (
            <g key={m.id}>
              <title>{`${m.id}: ${info.label}`}</title>
              <rect x={b.x} y={b.y} width={COL_W - 16} height={BOX_H} rx={6} className="replay-box" />
              <rect x={b.x} y={b.y} width={6} height={BOX_H} rx={2} style={{ fill: info.color }} />
              <text x={b.x + 14} y={b.y + 18} className="replay-mid">{m.id}</text>
              <text x={b.x + 14} y={b.y + 34} className="replay-state">{info.label}</text>
            </g>
          );
        })}
        {dots.map((d) => (
          <g key={d.id} className="replay-dot" style={{ transform: `translate(${d.pos.x}px, ${d.pos.y}px)` }}>
            <title>{d.tip}</title>
            <circle r={8} style={{ fill: PRODUCT_COLOR[d.product] ?? "#999" }} />
            <text textAnchor="middle" y={3.5}>{d.product}</text>
          </g>
        ))}
      </svg>
    </div>
  );
}

function Legend() {
  const shown = ["RUN", "SETUP", "MINOR_STOP", "TOOL_CHANGE", "BREAKDOWN", "IDLE", "MAINT", "HANDOVER"];
  return (
    <div className="legend small" style={{ marginTop: 8 }}>
      {STATES.filter((s) => shown.includes(s.key)).map((s) => (
        <span key={s.key}><span className="swatch" style={{ background: s.color }} /> {s.label}</span>
      ))}
      <span className="muted">|</span>
      {Object.entries(PRODUCT_COLOR).map(([p, c]) => (
        <span key={p}><span className="swatch" style={{ background: c, width: 10, height: 10, borderRadius: "50%", verticalAlign: 0 }} /> 제품 {p}</span>
      ))}
    </div>
  );
}
