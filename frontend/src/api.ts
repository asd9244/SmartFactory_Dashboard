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
  setSpeed: (speed: number) => post<{ requested_speed: number }>("/api/sim/speed", { speed }),
  clock: () => get<Clock>("/api/clock"),
  sensors: (machine: string, metric: string, since?: string, limit = 500) => {
    const q = new URLSearchParams({ metric, limit: String(limit) });
    if (since) q.set("since", since);
    return get<Point[]>(`/api/machines/${encodeURIComponent(machine)}/sensors?${q}`);
  },
};
