import { useEffect, useState } from "react";

// fetcher를 ms(현실 시간)마다 다시 불러 최신 값을 돌려준다. deps가 바뀌면 처음부터 다시.
export function usePoll<T>(fetcher: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    let alive = true;
    const tick = () =>
      fetcher()
        .then((d) => { if (alive) { setData(d); setError(undefined); } })
        .catch((e) => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    tick();
    const id = setInterval(tick, ms);
    return () => { alive = false; clearInterval(id); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { data, error };
}
