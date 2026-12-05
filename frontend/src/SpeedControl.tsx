import { useEffect, useState } from "react";
import { api } from "./api";

type Props = { options: number[]; current?: number };

// 배속 버튼. 누르면 backend에 요청하고, 시뮬레이터가 실제로 바꾼 배속(current)이 돌아오면 강조가 옮겨 간다.
export function SpeedControl({ options, current }: Props) {
  const [pending, setPending] = useState<number>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (pending !== undefined && current === pending) setPending(undefined);
  }, [current, pending]);

  const choose = async (speed: number) => {
    if (speed === current) return;
    setError(undefined);
    setPending(speed);
    try {
      await api.setSpeed(speed);
    } catch (e) {
      setPending(undefined);
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <div className="speed">
      <span className="label">배속</span>
      <div className="seg" role="radiogroup" aria-label="배속">
        {options.map((o) => (
          <button key={o} role="radio" aria-checked={o === current}
                  className={o === current ? "active" : o === pending ? "pending" : ""}
                  onClick={() => choose(o)} disabled={pending !== undefined}>
            ×{o}
          </button>
        ))}
      </div>
      <span className="hint">
        {pending !== undefined ? `×${pending} 적용 중…` : current !== undefined ? `현실 1초 = 공장 ${current}분` : ""}
      </span>
      {error && <span className="error small">{error}</span>}
    </div>
  );
}
