import { useEffect, useState } from "react";
import { api, type Live } from "./api";

// 공장 시각과 설비 상태를 WebSocket으로 받는다(결정 0001). 서버가 1초마다 밀어 준다.
// 연결이 끊기면 2초 뒤 다시 붙고, 그동안은 1초 폴링으로 대신한다.
export function useLive() {
  const [data, setData] = useState<Live>();
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    let alive = true;
    let ws: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let poll: ReturnType<typeof setInterval> | undefined;

    const pollOnce = () =>
      Promise.all([api.clock().catch(() => null), api.machineStatus()])
        .then(([clock, machines]) => { if (alive) { setData({ clock, machines }); setError(undefined); } })
        .catch((e) => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    const startPolling = () => { if (!poll) { pollOnce(); poll = setInterval(pollOnce, 1000); } };
    const stopPolling = () => { if (poll) { clearInterval(poll); poll = undefined; } };

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/api/ws/live`);
      ws.onopen = () => { if (alive) { setConnected(true); stopPolling(); } };
      ws.onmessage = (ev) => { if (alive) { setData(JSON.parse(ev.data) as Live); setError(undefined); } };
      ws.onclose = () => {
        if (!alive) return;
        setConnected(false);
        startPolling();
        retry = setTimeout(connect, 2000);
      };
    };
    startPolling();
    connect();
    return () => {
      alive = false;
      stopPolling();
      if (retry) clearTimeout(retry);
      ws?.close();
    };
  }, []);

  return { data, connected, error };
}
