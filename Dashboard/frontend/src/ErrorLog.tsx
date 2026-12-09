import { useState } from "react";
import { api } from "./api";
import { useFold } from "./Fold";
import { formatShort } from "./time";
import { usePoll } from "./usePoll";

// 최근 오류·경고(7일차, 결정 0029): 서비스들이 남긴 경고·오류. 터미널(docker logs) 없이 문제를 본다.
const SERVICES = ["simulator", "edge-gateway", "collector", "backend", "history"];
const SERVICE_TEXT: Record<string, string> = {
  simulator: "시뮬레이터", "edge-gateway": "엣지 게이트웨이", collector: "수집기", backend: "백엔드", history: "과거 데이터 생성",
};
const LEVEL_TEXT: Record<string, string> = { WARNING: "경고", ERROR: "오류", CRITICAL: "심각" };

export function ErrorLog() {
  const [service, setService] = useState("");
  const [level, setLevel] = useState("");
  const { data, error } = usePoll(() => api.errors(service || undefined, level || undefined), 5000, [service, level]);
  const fold = useFold(data?.rows ?? []);
  const total = (lv: string[]) => (data?.counts_24h ?? []).filter((c) => lv.includes(c.level)).reduce((a, c) => a + c.n, 0);
  return (
    <section className="card">
      <h2>최근 오류·경고</h2>
      <p className="sub">
        서비스들이 남긴 경고와 오류입니다(최근 것부터, 현실 시각 30일 보관). 같은 곳에서 같은 내용이 1분 안에 또 나면 한 줄로 묶고 "그사이 n번 더"로 적습니다.
        최근 24시간(현실): 오류 {total(["ERROR", "CRITICAL"])}건 · 경고 {total(["WARNING"])}건.
      </p>
      <div className="filters">
        <label>서비스{" "}
          <select value={service} onChange={(e) => setService(e.target.value)}>
            <option value="">전체</option>
            {SERVICES.map((s) => <option key={s} value={s}>{SERVICE_TEXT[s]}</option>)}
          </select>
        </label>
        <label>수준{" "}
          <select value={level} onChange={(e) => setLevel(e.target.value)}>
            <option value="">경고 이상 전부</option>
            <option value="ERROR">오류 이상만</option>
          </select>
        </label>
      </div>
      {error && <p className="error">연결 문제: {error}</p>}
      {data && data.rows.length === 0 ? <p className="sub">기록이 없습니다.</p> : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>현실 시각</th><th>공장 시각</th><th>서비스</th><th>수준</th><th>내용</th></tr></thead>
            <tbody>
              {fold.shown.map((r) => (
                <tr key={r.id}>
                  <td className="small">{formatShort(r.real_ts)}</td>
                  <td className="small muted">{r.factory_ts ? formatShort(r.factory_ts) : "—"}</td>
                  <td>{SERVICE_TEXT[r.service] ?? r.service}</td>
                  <td><span className={`tag ${r.level === "WARNING" ? "risk" : "stop"}`}>{LEVEL_TEXT[r.level] ?? r.level}</span></td>
                  <td>
                    {r.message}
                    {r.repeat > 0 && <span className="muted small"> (그사이 {r.repeat}번 더)</span>}
                    <div className="muted small mono">{r.logger}</div>
                    {r.detail && <details><summary className="small">자세히(Traceback)</summary><pre className="small">{r.detail}</pre></details>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {fold.toggle}
    </section>
  );
}
