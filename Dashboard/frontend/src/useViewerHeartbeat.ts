import { useEffect } from "react";
import { api } from "./api";

// 탭이 보이는 동안 intervalS(현실 초)마다 "보고 있음" 신호를 보낸다(결정 0034).
// 탭을 닫거나 숨기면 신호가 끊기고, 설정 시간이 지나면 백엔드가 공장 시간을 멈춘다.
export function useViewerHeartbeat(intervalS?: number) {
  useEffect(() => {
    if (!intervalS) return;
    const beat = () => { if (document.visibilityState === "visible") api.heartbeat(); };
    beat();
    const id = window.setInterval(beat, intervalS * 1000);
    document.addEventListener("visibilitychange", beat);
    return () => { window.clearInterval(id); document.removeEventListener("visibilitychange", beat); };
  }, [intervalS]);
}
