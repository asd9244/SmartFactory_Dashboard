// backend REST API 호출. 화면은 이 파일만 거쳐서 데이터를 가져온다.
export type SensorInfo = { metric: string; label: string; unit: string };
export type MachineInfo = { id: string; process: string; sensors: SensorInfo[] };
export type Point = { ts: string; value: number };
export type Clock = { factory_ts: string; speed: number; updated_at: string };
export type SimSettings = {
  speed_options: number[];
  handover_min: number;
  shifts: { name: string; start: string; hours: number }[];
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

export const api = {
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
  summary: (hours = 24) => get<Summary>(`/api/summary?hours=${hours}`),
  orders: (limit = 200) => get<Order[]>(`/api/orders?limit=${limit}`),
  addOrder: (o: { customer: string; product: string; qty: number; due_days: number }) =>
    post<{ order_id: string }>("/api/orders", o),
  stock: () => get<Stock>("/api/stock"),
  costs: (days = 7) => get<Cost[]>(`/api/costs?days=${days}`),
  injectFault: (machine: string, kind: string) => post<{ cmd_id: string }>("/api/control/fault", { machine, kind }),
  clock: () => get<Clock>("/api/clock"),
  pdm: () => get<PdmStatus>("/api/pdm"),
  pdmHistory: (machine: string, hours: number) =>
    get<ScorePoint[]>(`/api/machines/${encodeURIComponent(machine)}/pdm?hours=${hours}`),
  alarms: (machine: string, days = 30) =>
    get<AlarmItem[]>(`/api/machines/${encodeURIComponent(machine)}/alarms?days=${days}`),
  reliability: (machine: string, days: number) =>
    get<Reliability>(`/api/machines/${encodeURIComponent(machine)}/reliability?days=${days}`),
  schedule: (hoursBack = 24) => get<Gantt>(`/api/schedule?hours_back=${hoursBack}`),
  reschedule: () => post<{ queued: boolean }>("/api/schedule/run", {}),
  maintain: (machine: string, kind: string) =>
    post<{ cmd_id: string }>(`/api/machines/${encodeURIComponent(machine)}/maintenance`, { kind }),
  sensors: (machine: string, metric: string, since?: string, limit = 500) => {
    const q = new URLSearchParams({ metric, limit: String(limit) });
    if (since) q.set("since", since);
    return get<Point[]>(`/api/machines/${encodeURIComponent(machine)}/sensors?${q}`);
  },
};
