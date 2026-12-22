import { useEffect, useState } from "react";
import { api, type MachineInfo, type SimSettings } from "./api";
import { ControlPage } from "./ControlPage";
import { EquipmentPage } from "./EquipmentPage";
import { ListRows } from "./Fold";
import { FlowPage } from "./FlowPage";
import { MainPage } from "./MainPage";
import { OrdersPage } from "./OrdersPage";
import { SchedulePage } from "./SchedulePage";
import { SensorPage } from "./SensorPage";
import { SpeedControl } from "./SpeedControl";
import { StatusPage } from "./StatusPage";
import { TwinPage } from "./TwinPage";
import { WarehousePage } from "./WarehousePage";
import { WorkPage } from "./WorkPage";
import { href } from "./route";
import { formatMD } from "./time";
import { useLive } from "./useLive";
import { useViewerHeartbeat } from "./useViewerHeartbeat";

// 화면 탭. lede는 제목 아래 한 줄 설명(생산 흐름은 화면이 직접 제목을 그린다)
const PAGES = [
  { key: "main", label: "메인", lede: "계획 대비 실적, 품질, 납기와 설비 상태를 한눈에" },
  { key: "flow", label: "생산 흐름", lede: "" },
  { key: "status", label: "설비 현황", lede: "설비마다 시간을 어디에 썼는지, 지금 무엇을 하는지" },
  { key: "equipment", label: "설비 상세", lede: "센서 추세, 고장 조짐(이상 점수·남은 수명)과 보전" },
  { key: "work", label: "작업지시·실적", lede: "작업지시의 계획과 실제, 제품 LOT의 이력" },
  { key: "orders", label: "주문·자재·원가", lede: "주문과 납기 예측, 자재·완제품 재고, 제품별 원가" },
  { key: "warehouse", label: "창고 현황", lede: "자재창고·제품창고의 랙 번지별 팔레트와 입·출고(지게차)를 실시간으로" },
  { key: "schedule", label: "스케줄", lede: "설비마다 작업 순서와 시각. 고장·새 LOT이 생기면 다시 계획합니다" },
  { key: "twin", label: "시뮬레이션 실험", lede: "지금 공장을 복사해 조건 하나를 바꾸고, 미래 며칠을 돌려 현재 조건과 비교합니다" },
  { key: "sensor", label: "센서", lede: "설비 센서 값의 흐름" },
  { key: "control", label: "제어", lede: "주문 넣기, 고장 넣기, 계획 보전, 최근 오류·경고" },
] as const;
type PageKey = (typeof PAGES)[number]["key"];

// 주소의 # 뒤가 화면 경로: #/flow/order/O1202-03 → ["flow", "order", "O1202-03"]
function readHash(): string[] {
  const parts = window.location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  return PAGES.some((p) => p.key === parts[0]) ? parts : ["main"];
}

export default function App() {
  const [path, setPath] = useState<string[]>(readHash);
  const [machines, setMachines] = useState<MachineInfo[]>([]);
  const [sim, setSim] = useState<SimSettings>();
  const [error, setError] = useState<string>();
  useViewerHeartbeat(sim?.heartbeat_s);   // 이 탭이 보이는 동안만 "보고 있음" 신호(결정 0034)
  const live = useLive();   // 공장 시각과 설비 상태: WebSocket(끊기면 폴링)
  const clock = live.data?.clock;
  const page = path[0] as PageKey;
  const info = PAGES.find((p) => p.key === page)!;

  useEffect(() => {
    api.machines().then(setMachines).catch((e) => setError(String(e)));
    api.sim().then(setSim).catch((e) => setError(String(e)));
    const onHash = () => { setPath(readHash()); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  return (
    <div className="viz-root">
      <div className="topbar">
        <div className="in">
          <span className="brand">Smart Factory</span>
          <nav className="pages" aria-label="화면">
            {PAGES.map((p) => (
              <a key={p.key} href={href(p.key)} className={page === p.key ? "active" : ""}
                 aria-current={page === p.key ? "page" : undefined}>{p.label}</a>
            ))}
          </nav>
          <div className="clock" aria-live="polite">
            <span title="공장 시각"><strong>{clock ? formatMD(clock.factory_ts) : "—"}</strong></span>
            {clock?.speed === 0 && <span className="tag stop" style={{ margin: 0 }}>멈춤</span>}
            <SpeedControl options={sim?.speed_options ?? []} current={clock?.speed} idlePauseS={sim?.idle_pause_s} />
            <span className={`live${live.connected ? " on" : ""}`} title="실시간 연결 방식">
              <i aria-hidden />{live.connected ? "실시간" : "재연결 중"}
            </span>
          </div>
        </div>
      </div>
      <ListRows.Provider value={sim?.list_rows ?? 10}>
      <main>
        {page !== "flow" && <>
          <h1>{info.label}</h1>
          <div className="lede">{info.lede}</div>
          <div style={{ height: 28 }} />
        </>}
        {error && <p className="error">연결 문제: {error}</p>}
        {page === "main" && <MainPage live={live.data?.machines} />}
        {page === "flow" && <FlowPage path={path.slice(1)} />}
        {page === "status" && <StatusPage />}
        {page === "equipment" && machines.length > 0 && <EquipmentPage machines={machines} live={live.data?.machines} />}
        {page === "work" && <WorkPage machineIds={machines.map((m) => m.id)} defectAlert={sim?.lot_defect_alert} />}
        {page === "orders" && <OrdersPage />}
        {page === "warehouse" && <WarehousePage />}
        {page === "schedule" && <SchedulePage />}
        {page === "twin" && <TwinPage />}
        {page === "sensor" && machines.length > 0 && <SensorPage machines={machines} sim={sim} />}
        {page === "control" && machines.length > 0 && <ControlPage machines={machines} />}
      </main>
      </ListRows.Provider>
    </div>
  );
}
