import { useEffect, useState } from "react";
import { api } from "./api";

type Props = { options: number[]; current?: number; idlePauseS?: number };

// 배속 버튼과 멈춤 버튼. 시뮬레이터가 멈추면 배속 0으로 알려 온다(current === 0).
// 누르면 backend에 요청하고, 시뮬레이터가 실제로 바꾼 값(current)이 돌아오면 강조가 옮겨 간다.
export function SpeedControl({ options, current, idlePauseS }: Props) {
  const [pending, setPending] = useState<number>();   // 바꾸는 중인 배속(0 = 멈춤)
  const [error, setError] = useState<string>();
  const paused = current === 0;

  useEffect(() => {
    if (pending === undefined) return;
    if (current === pending) setPending(undefined);
  }, [current, pending]);

  const run = async (target: number, call: () => Promise<unknown>) => {
    setError(undefined);
    setPending(target);
    try {
      await call();
    } catch (e) {
      setPending(undefined);
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  // 멈춘 상태에서 배속을 누르면 그 배속으로 다시 흐른다
  const choose = (speed: number) => {
    if (speed === current) return;
    run(speed, async () => {
      await api.setSpeed(speed);
      if (paused) await api.setPaused(false);
    });
  };
  const togglePause = () => run(paused ? -1 : 0, () => api.setPaused(!paused));

  useEffect(() => {   // 다시 흐름 요청(-1)은 배속이 0이 아니게 되면 끝난 것
    if (pending === -1 && current !== undefined && current !== 0) setPending(undefined);
  }, [current, pending]);

  return (
    <div className="speed">
      <button className={`pause${paused ? " on" : ""}`} onClick={togglePause} disabled={pending !== undefined}
              aria-pressed={paused} title={(paused ? "공장 시간을 다시 흐르게 합니다" : "공장 시간을 멈춥니다. 화면은 멈춘 시각 그대로 볼 수 있습니다")
                     + (idlePauseS ? `. 이 화면을 ${Math.round(idlePauseS / 60)}분 넘게 아무도 보지 않으면 저절로 멈춥니다` : "")}>
        {pending === 0 ? "멈추는 중…" : pending === -1 ? "시작하는 중…" : paused ? "다시 시작" : "멈춤"}
      </button>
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
      {error && <span className="error small">{error}</span>}
    </div>
  );
}
