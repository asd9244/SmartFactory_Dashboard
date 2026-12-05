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
  id: string; process: string; state: string | null; since: string | null; wo_id: string | null;
  open_work_orders: number;
};
export type Oee = {
  machine_id: string; process: string; window_start: string; window_end: string;
  planned_min: number; run_min: number;
  availability: number | null; performance: number | null; quality: number | null; oee: number | null;
  idle_share: number | null; minutes: Record<string, number>;
  produced: number; inspected: number; good: number;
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
  clock: () => get<Clock>("/api/clock"),
  sensors: (machine: string, metric: string, since?: string, limit = 500) => {
    const q = new URLSearchParams({ metric, limit: String(limit) });
    if (since) q.set("since", since);
    return get<Point[]>(`/api/machines/${encodeURIComponent(machine)}/sensors?${q}`);
  },
};
