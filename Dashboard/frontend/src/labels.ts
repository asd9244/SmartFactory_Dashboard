// 화면에 쓰는 이름과 색. 색은 styles.css의 변수(라이트·다크 각각)를 가리킨다.

// 설비 상태: 시간 구성 막대와 상태 표시에 같은 순서·같은 색을 쓴다
export const STATES: { key: string; label: string; color: string }[] = [
  { key: "RUN", label: "가공", color: "var(--st-run)" },
  { key: "SETUP", label: "셋업", color: "var(--st-setup)" },
  { key: "MINOR_STOP", label: "짧은 정지", color: "var(--st-minor)" },
  { key: "TOOL_CHANGE", label: "공구 교체", color: "var(--st-tool)" },
  { key: "IDLE", label: "대기", color: "var(--st-idle)" },
  { key: "HANDOVER", label: "인수인계", color: "var(--st-handover)" },
  { key: "OFF", label: "비근무", color: "var(--st-handover)" },
];
export const stateInfo = (key: string | null | undefined) =>
  STATES.find((s) => s.key === key) ?? { key: "", label: "—", color: "var(--grid)" };

export const WO_STATUS: Record<string, string> = {
  PLANNED: "하달 전", WAITING: "대기", RUNNING: "진행 중", DONE: "완료",
};
export const LOT_STATUS: Record<string, string> = { WAITING: "시작 전", RUNNING: "진행 중", DONE: "완료" };

export const pct = (v: number | null | undefined, digits = 1) =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(digits)}%`;
