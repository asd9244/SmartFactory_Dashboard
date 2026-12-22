// backend REST API 호출. 화면은 이 파일만 거쳐서 데이터를 가져온다.
export type SensorInfo = { metric: string; label: string; unit: string };
export type MachineInfo = { id: string; process: string; sensors: SensorInfo[] };
export type Point = { ts: string; value: number };
export type Clock = { factory_ts: string; speed: number; updated_at: string };
export type SimSettings = {
  speed_options: number[];
  handover_min: number;
  shifts: { name: string; start: string; hours: number }[];
  lot_defect_alert: number;   // LOT 불량률이 이 값을 넘으면 빨간색
  list_rows: number;          // 긴 표에서 처음 보이는 줄 수
  heartbeat_s: number;        // 화면이 보이는 동안 "보고 있음" 신호 간격(현실 초)
  idle_pause_s: number;       // 신호가 이 초 동안 없으면 공장 시간이 멈춘다(결정 0034)
};

export type WorkOrder = {
  wo_id: string; lot_id: string; seq: number; process: string; machine_id: string; product: string; qty: number;
  planned_start: string; planned_end: string; dispatched_ts: string | null;
  actual_start: string | null; actual_end: string | null;
  produced: number; failed: number; progress: number;
  status: "PLANNED" | "WAITING" | "RUNNING" | "DONE";
};
export type Lot = {
  lot_id: string; order_id: string; customer: string; product: string; qty: number; material_lot: string;
  created_ts: string; due_ts: string; steps_done: number; steps_total: number; current_process: string | null;
  inspected: number; good: number; failed: number; started: string | null; finished: string | null;
  status: "WAITING" | "RUNNING" | "DONE";
};
export type LotTrace = {
  lot: Lot; work_orders: WorkOrder[];
  failed_pieces: { ts: string; piece: number; diameter: number }[];
};
export type MachineStatus = {
  id: string; process: string; state: string | null; cause: string | null; since: string | null; wo_id: string | null;
  open_work_orders: number;
};
export type Wait = { kind: "breakdown" | "maintenance" | "queue" | "material"; where: string; hours: number; text: string };
export type Order = {
  order_id: string; customer: string; product: string; qty: number; due_ts: string; created_ts: string;
  source: string; allocated: number; make_qty: number; good: number; inspected: number; waiting_lots: number;
  status: "WAIT_MATERIAL" | "IN_PROGRESS" | "SHIPPED"; shipped_ts: string | null; predicted_end: string | null;
  margin_hours: number | null; late: boolean | null; wait: Wait | null;
};
export type MachineLive = {
  id: string; process: string; state: string | null; cause: string | null; since: string | null;
  wo_id: string | null; queue: number; backlog_hours: number; repair_until: string | null;
};
export type Summary = {
  window_start: string; window_end: string; planned: number; good: number; inspected: number;
  achievement: number | null; defect_rate: number | null; shipped: number; on_time: number;
  on_time_rate: number | null; bottleneck: string | null; machines: MachineLive[]; late_orders: Order[];
};
export type Stock = {
  materials: { material: string; stock: number; on_order: number; waiting: number; position: number;
    reorder_point: number; order_qty: number; lead_days: number; unit_cost: number }[];
  purchases: { po_id: string; material: string; qty: number; ordered_ts: string; due_ts: string;
    received_ts: string | null }[];
  finished: { product: string; waiting_shipment: number; free: number }[];
};
export type Cost = {
  product: string; lots: number; started: number; good: number; material: number; processing: number;
  defect_loss: number; unit_cost: number | null;
};
export type Live = { clock: Clock | null; machines: MachineStatus[] };
export type Oee = {
  machine_id: string; process: string; window_start: string; window_end: string;
  planned_min: number; run_min: number;
  availability: number | null; performance: number | null; quality: number | null; oee: number | null;
  idle_share: number | null; minutes: Record<string, number>;
  produced: number; inspected: number; good: number;
};

export type PdmNow = {
  machine_id: string; ts: string | null; level: number; level_text: string; score: number | null;
  cause: string | null; rul_run_h: number | null; rul_cal_h: number | null; rul_text: string | null;
  reason: string | null; baseline_alarm: boolean | null; ratios: Record<string, number>;
};
export type PdmStatus = { enabled: boolean; model: Record<string, unknown>; warn_hours: number | null; machines: PdmNow[] };
// 센서 경보 기준(센서 화면): 제품별 평소 값과 주의 기준, 고장 원인별 조짐
export type SensorLimit = {
  metric: string; label: string; unit: string;
  products: { product: string; usual: number | null; caution: number | null; usual_worn: number | null;
    low: number | null; high: number | null }[];
  margin: number | null; hours: number | null; raw_limit: number | null; signs: string[];
};

export type ScorePoint = {
  ts: string; score: number; level: number; rul_run_h: number | null; rul_cal_h: number | null;
  baseline_alarm: boolean; ratios: Record<string, number>;
};
export type AlarmItem = { ts: string; kind: string; text: string };
export type Reliability = {
  window_start: string; window_end: string; run_h: number; failures: number; mtbf_h: number | null;
  repair_h: number; mttr_h: number | null; by_cause: Record<string, number>; maintenance: number;
};

export type GanttBar = {
  wo_id: string; lot_id: string; order_id: string; seq: number; machine_id: string; product: string; qty: number;
  planned_start: string; planned_end: string; actual_start: string | null; actual_end: string | null; due_ts: string;
  status: "done" | "running" | "queued" | "held";
};
export type GanttDown = { machine_id: string; state: "BREAKDOWN" | "MAINT"; start: string; end: string | null };
export type RunItem = { wo_id: string; machine_id: string; lot_id: string; product: string; start: string; end: string; setup: boolean };
export type ScheduleRun = {
  run_id: number; ts: string; trigger: string; method: string; status: string; n_ops: number;
  tardy_min: number; setup_min: number; items: RunItem[];
};
export type Gantt = {
  now: string; method: string; window_start: string; window_end: string; machines: string[];
  bars: GanttBar[]; downs: GanttDown[]; runs: ScheduleRun[];
};

// 생산 흐름(5-2)
export type FlowReason = { kind: "breakdown" | "maintenance" | "queue" | "material"; where: string; until?: string | null; ahead?: number };
export type FlowLot = {
  lot_id: string; order_id: string; product: string; qty: number; lot_kind: string; stage: string; running: boolean;
  since: string | null; wait_hours: number; blocked: boolean; risk: boolean; due: string;
  machine: string | null; planned_start: string | null; reason?: FlowReason;
};
export type FlowDown = { machine: string; state: string; cause: string | null; since: string | null; until: string | null };
export type FlowStage = {
  key: string; label: string; count: number; unit: string; run: number; wait: number; process?: boolean;
  incoming?: number; below?: string[]; open?: number; next_receipt?: string | null; blocked?: number;
  down?: FlowDown[]; bottleneck?: boolean; late?: number;
};
export type FlowAttention =
  | ({ kind: "blocked" } & FlowLot)
  | { kind: "risk"; order_id: string; product: string; qty: number; due: string; end: string; late_hours: number;
      wait: Wait | null };
export type FlowOverview = {
  now: string; blocked_wait_hours: number; stats_days: number;
  summary: { orders: number; lots: number; qty: number; avg_lead_hours: number | null; wait_pct: number | null;
             risk: number; blocked: number };
  stages: FlowStage[]; attention: FlowAttention[];
  materials: { name: string; products: string[]; stock: number; reorder_point: number; order_qty: number;
               incoming: { due: string; qty: number }[] }[];
  purchases: { po_id: string; material: string; qty: number; ordered: string; due: string; received: string | null }[];
};
export type FlowStageDetail = {
  now: string; process: string; seq: number; bottleneck: boolean; blocked_wait_hours: number; stats_days: number;
  machines: { machine: string; state: string | null; since: string | null; cause: string | null; down: FlowDown | null }[];
  stats: { avg_wait_hours: number | null; avg_run_hours: number | null; n: number; others_avg_wait_hours: number | null };
  waiting: FlowLot[];
  running: (FlowLot & { start: string; produced: number; forecast_end: string | null })[];
  done_today: { lot_id: string; order_id: string; product: string; qty: number; machine: string; start: string | null;
                done: string; hours: number | null; setup_min: number | null; good: number; bad: number }[];
};
export type FlowStep = {
  seq: number; process: string; machine: string; qty: number; planned_start: string; planned_end: string;
  ready: string | null; start: string | null; done: string | null; produced: number; good: number; bad: number;
  forecast_start: string | null; forecast_end: string | null; blocked: boolean;
};
export type FlowOrderDetail = {
  now: string; blocked_wait_hours: number; processes: string[];
  order: { order_id: string; customer: string; product: string; qty: number; due: string; created: string;
           source: string; allocated: number; shipped: string | null };
  forecast_end: string | null; risk: boolean; late_hours: number | null; wait: Wait | null;
  lots: (FlowLot & { material: string; material_lot: string | null; issued: string | null; created: string;
                     steps: FlowStep[] })[];
};

// 디지털 트윈 실험(6일차, 결정 0025)
export type TwinCondition = { id?: string; label: string; machines: number; policy: string; scheduling: string };
export type TwinOptions = { days_options: number[]; conditions: TwinCondition[]; baseline: TwinCondition };
export type TwinResult = {
  condition: TwinCondition;
  good: number; inspected: number; shipped_orders: number;
  on_time: number; on_time_rate: number | null;
  oee_avg: number | null; oee_by_machine: Record<string, number | null>;
  breakdowns: number; maintenances: number; breakdown_h: number; maint_h: number;
};
// 실험 다시 보기(2D 배치도): 시각은 실험 시작부터 분
export type TwinReplay = {
  start_ts: string; minutes: number; bin_min: number; processes: string[];
  machines: { id: string; process: string }[];
  states: Record<string, [number, string][]>;
  lots: { id: string; product: string; order_id: string; path: [number, string][] }[];
  good_cum: number[];
};
export type TwinReplayJob = { id: string; baseline: TwinReplay; variant: TwinReplay };
// 오류 기록(결정 0029)
export type ErrorRow = { id: number; factory_ts: string | null; real_ts: string; service: string; level: string;
  logger: string; message: string; detail: string | null; repeat: number };
export type ErrorLogData = { counts_24h: { service: string; level: string; n: number }[]; rows: ErrorRow[] };

// 창고 현황(결정 0028)
export type WhRack = { id: string; wh: "material" | "product"; item: string; bays: number; levels: number };
export type WhPallet = { id: string; wh: "material" | "product"; item: string; qty: number; loc: string; since: string;
  order_id: string | null };
export type WhMove = { seq: number; ts: string; kind: "자재 입고" | "자재 출고" | "제품 입고" | "제품 출고"; item: string;
  qty: number; pallet: string; from: string; to: string; ref: string; note: string };
export type Warehouse = { ts: string; racks: WhRack[]; pallets: WhPallet[]; moves: WhMove[];
  summary: Record<string, Record<string, { qty: number; pallets: number; waiting: number; free: number }>>;
  reserved: Record<string, number> };
export type TwinJob = {
  id: string; condition: string; days: number;
  status: "queued" | "snapshot" | "running" | "done" | "error";
  progress: number; started_at: string; snapshot_ts: string | null;
  baseline: TwinResult | null; variant: TwinResult | null; error: string | null;
};

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${res.status} ${path}`);
  return res.json() as Promise<T>;
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const detail = await res.json().then((b) => b.detail).catch(() => res.statusText);
    throw new Error(String(detail));
  }
  return res.json() as Promise<T>;
}

// 화면이 보이는 동안 보내는 "보고 있음" 신호(결정 0034). 실패해도 화면에는 알리지 않는다
const heartbeat = () => fetch("/api/viewer/heartbeat", { method: "POST" }).catch(() => undefined);

export const api = {
  heartbeat,
  machines: () => get<MachineInfo[]>("/api/machines"),
  sim: () => get<SimSettings>("/api/sim"),
  machineStatus: () => get<MachineStatus[]>("/api/machines/status"),
  oee: (hours = 24) => get<Oee[]>(`/api/oee?hours=${hours}`),
  lots: (limit = 100) => get<Lot[]>(`/api/lots?limit=${limit}`),
  lotTrace: (lotId: string) => get<LotTrace>(`/api/lots/${encodeURIComponent(lotId)}`),
  workOrders: (machineId?: string, limit = 200) => {
    const q = new URLSearchParams({ limit: String(limit) });
    if (machineId) q.set("machine_id", machineId);
    return get<WorkOrder[]>(`/api/work-orders?${q}`);
  },
  setSpeed: (speed: number) => post<{ requested_speed: number }>("/api/sim/speed", { speed }),
  setPaused: (paused: boolean) => post<{ requested_paused: boolean }>("/api/sim/pause", { paused }),
  summary: (hours = 24) => get<Summary>(`/api/summary?hours=${hours}`),
  orders: (limit = 200) => get<Order[]>(`/api/orders?limit=${limit}`),
  addOrder: (o: { customer: string; product: string; qty: number; due_days: number }) =>
    post<{ order_id: string }>("/api/orders", o),
  stock: () => get<Stock>("/api/stock"),
  costs: (days = 7) => get<Cost[]>(`/api/costs?days=${days}`),
  injectFault: (machine: string, kind: string) => post<{ cmd_id: string }>("/api/control/fault", { machine, kind }),
  clock: () => get<Clock>("/api/clock"),
  pdm: () => get<PdmStatus>("/api/pdm"),
  sensorLimits: (machine: string) => get<SensorLimit[]>(`/api/machines/${encodeURIComponent(machine)}/sensor-limits`),
  pdmHistory: (machine: string, hours: number) =>
    get<ScorePoint[]>(`/api/machines/${encodeURIComponent(machine)}/pdm?hours=${hours}`),
  alarms: (machine: string, days = 30) =>
    get<AlarmItem[]>(`/api/machines/${encodeURIComponent(machine)}/alarms?days=${days}`),
  reliability: (machine: string, days: number) =>
    get<Reliability>(`/api/machines/${encodeURIComponent(machine)}/reliability?days=${days}`),
  schedule: (hoursBack = 24) => get<Gantt>(`/api/schedule?hours_back=${hoursBack}`),
  reschedule: () => post<{ queued: boolean }>("/api/schedule/run", {}),
  flow: () => get<FlowOverview>("/api/flow"),
  twinOptions: () => get<TwinOptions>("/api/twin/options"),
  twinRun: (condition: string, days: number) => post<{ id: string }>("/api/twin/runs", { condition, days }),
  twinLatest: () => get<TwinJob | null>("/api/twin/runs/latest"),
  errors: (service?: string, level?: string) => {
    const q = new URLSearchParams({ limit: "200" });
    if (service) q.set("service", service);
    if (level) q.set("level", level);
    return get<ErrorLogData>(`/api/errors?${q}`);
  },
  warehouse: (moves = 60) => get<Warehouse>(`/api/warehouse?moves=${moves}`),
  twinReplay: () => get<TwinReplayJob>("/api/twin/runs/latest/replay"),
  flowStage: (process: string) => get<FlowStageDetail>(`/api/flow/stage/${encodeURIComponent(process)}`),
  flowOrder: (orderId: string) => get<FlowOrderDetail>(`/api/flow/orders/${encodeURIComponent(orderId)}`),
  maintain: (machine: string, kind: string) =>
    post<{ cmd_id: string }>(`/api/machines/${encodeURIComponent(machine)}/maintenance`, { kind }),
  sensors: (machine: string, metric: string, since?: string, limit = 500) => {
    const q = new URLSearchParams({ metric, limit: String(limit) });
    if (since) q.set("since", since);
    return get<Point[]>(`/api/machines/${encodeURIComponent(machine)}/sensors?${q}`);
  },
};
