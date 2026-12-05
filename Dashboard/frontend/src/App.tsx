import { useEffect, useState } from "react";
import { api, type MachineInfo, type SimSettings } from "./api";
import { SensorPage } from "./SensorPage";
import { SpeedControl } from "./SpeedControl";
import { StatusPage } from "./StatusPage";
import { WorkPage } from "./WorkPage";
import { formatFactoryTime } from "./time";
import { usePoll } from "./usePoll";

const PAGES = [
  { key: "status", label: "설비 현황" },
  { key: "work", label: "작업지시·실적" },
  { key: "sensor", label: "센서" },
] as const;
type PageKey = (typeof PAGES)[number]["key"];

// 머리말(공장 시각, 배속)과 화면 탭. 각 화면은 따로 파일에 있다.
export default function App() {
  const [page, setPage] = useState<PageKey>("status");
  const [machines, setMachines] = useState<MachineInfo[]>([]);
  const [sim, setSim] = useState<SimSettings>();
  const [error, setError] = useState<string>();
  const clock = usePoll(() => api.clock(), 1000);

  useEffect(() => {
    api.machines().then(setMachines).catch((e) => setError(String(e)));
    api.sim().then(setSim).catch((e) => setError(String(e)));
  }, []);

  return (
    <div className="viz-root">
      <header>
        <h1>스마트팩토리 대시보드</h1>
        <div className="clock" aria-live="polite">
          <span className="label">공장 시각</span>
          <strong>{clock.data ? formatFactoryTime(clock.data.factory_ts) : "—"}</strong>
          <SpeedControl options={sim?.speed_options ?? []} current={clock.data?.speed} />
        </div>
      </header>
      <nav className="pages" role="tablist" aria-label="화면">
        {PAGES.map((p) => (
          <button key={p.key} role="tab" aria-selected={page === p.key}
                  className={page === p.key ? "active" : ""} onClick={() => setPage(p.key)}>
            {p.label}
          </button>
        ))}
      </nav>
      {error && <p className="error">연결 문제: {error}</p>}
      {page === "status" && <StatusPage />}
      {page === "work" && <WorkPage machineIds={machines.map((m) => m.id)} />}
      {page === "sensor" && machines.length > 0 && <SensorPage machines={machines} sim={sim} />}
    </div>
  );
}
