import { useEffect, useState } from "react";
import { api, type MachineInfo, type SimSettings } from "./api";
import { ControlPage } from "./ControlPage";
import { EquipmentPage } from "./EquipmentPage";
import { MainPage } from "./MainPage";
import { OrdersPage } from "./OrdersPage";
import { SchedulePage } from "./SchedulePage";
import { SensorPage } from "./SensorPage";
import { SpeedControl } from "./SpeedControl";
import { StatusPage } from "./StatusPage";
import { WorkPage } from "./WorkPage";
import { formatFactoryTime } from "./time";
import { useLive } from "./useLive";

const PAGES = [
  { key: "main", label: "메인" },
  { key: "status", label: "설비 현황" },
  { key: "equipment", label: "설비 상세" },
  { key: "work", label: "작업지시·실적" },
  { key: "orders", label: "주문·자재·원가" },
  { key: "schedule", label: "스케줄" },
  { key: "sensor", label: "센서" },
  { key: "control", label: "제어" },
] as const;
type PageKey = (typeof PAGES)[number]["key"];

// 머리말(공장 시각, 배속)과 화면 탭. 각 화면은 따로 파일에 있다.
export default function App() {
  const [page, setPage] = useState<PageKey>("main");
  const [machines, setMachines] = useState<MachineInfo[]>([]);
  const [sim, setSim] = useState<SimSettings>();
  const [error, setError] = useState<string>();
  const live = useLive();   // 공장 시각과 설비 상태: WebSocket(끊기면 폴링)
  const clock = live.data?.clock;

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
          <strong>{clock ? formatFactoryTime(clock.factory_ts) : "—"}</strong>
          <SpeedControl options={sim?.speed_options ?? []} current={clock?.speed} />
          <span className="muted small" title="실시간 연결 방식">{live.connected ? "실시간" : "재연결 중(폴링)"}</span>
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
      {page === "main" && <MainPage live={live.data?.machines} />}
      {page === "status" && <StatusPage />}
      {page === "equipment" && machines.length > 0 && <EquipmentPage machines={machines} live={live.data?.machines} />}
      {page === "work" && <WorkPage machineIds={machines.map((m) => m.id)} />}
      {page === "orders" && <OrdersPage />}
      {page === "schedule" && <SchedulePage />}
      {page === "sensor" && machines.length > 0 && <SensorPage machines={machines} sim={sim} />}
      {page === "control" && machines.length > 0 && <ControlPage machines={machines} />}
    </div>
  );
}
