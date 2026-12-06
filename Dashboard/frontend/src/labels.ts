// 화면에 쓰는 이름과 색. 색은 styles.css의 변수(라이트·다크 각각)를 가리킨다.

// 설비 상태: 시간 구성 막대와 상태 표시에 같은 순서·같은 색을 쓴다
export const STATES: { key: string; label: string; color: string }[] = [
  { key: "RUN", label: "가공", color: "var(--st-run)" },
  { key: "SETUP", label: "셋업", color: "var(--st-setup)" },
  { key: "MINOR_STOP", label: "짧은 정지", color: "var(--st-minor)" },
  { key: "TOOL_CHANGE", label: "공구 교체", color: "var(--st-tool)" },
  { key: "BREAKDOWN", label: "고장", color: "var(--st-down)" },
  { key: "IDLE", label: "대기", color: "var(--st-idle)" },
  { key: "MAINT", label: "계획 보전", color: "var(--st-handover)" },   // 계획 정지라 인수인계와 같은 회색
  { key: "HANDOVER", label: "인수인계", color: "var(--st-handover)" },
  { key: "OFF", label: "비근무", color: "var(--st-handover)" },
];
export const stateInfo = (key: string | null | undefined) =>
  STATES.find((s) => s.key === key) ?? { key: "", label: "—", color: "var(--grid)" };

export const WO_STATUS: Record<string, string> = {
  PLANNED: "하달 전", WAITING: "대기", RUNNING: "진행 중", DONE: "완료",
};
export const LOT_STATUS: Record<string, string> = { WAITING: "시작 전", RUNNING: "진행 중", DONE: "완료" };

export const CAUSE: Record<string, string> = { random: "돌발 고장", bearing: "베어링 고장", cooling: "냉각 이상" };
export const FAULT_KINDS: { key: string; label: string; process?: string; help: string }[] = [
  { key: "breakdown", label: "돌발 고장 발생", help: "지금 바로 멈추고 1~3시간 수리합니다." },
  { key: "bearing", label: "베어링 마모 빠르게 시작", process: "밀링",
    help: "진동이 점점 커지다가 가공 8시간 뒤 고장 납니다(수리 4~8시간)." },
  { key: "cooling", label: "냉각 이상 시작", process: "연마",
    help: "냉각수 온도가 오르고 불량이 늘다가 가공 6시간 뒤 멈춥니다(정비 1시간)." },
];
// 예지보전 경보 단계: 색만으로 구분하지 않고 아이콘 + 글자를 함께 쓴다
export const LEVELS: { icon: string; label: string; color: string }[] = [
  { icon: "○", label: "정상", color: "var(--text-secondary)" },
  { icon: "●", label: "주의", color: "var(--warning)" },
  { icon: "▲", label: "경고", color: "var(--critical)" },
];
export const MAINT_KINDS: Record<string, { kind: string; label: string; help: string }> = {
  밀링: { kind: "bearing", label: "베어링 교체", help: "지금 깎는 제품 하나를 마친 뒤 2시간 멈추고 베어링을 새것으로 바꿉니다(계획 정지)." },
  연마: { kind: "cooling", label: "냉각 장치 정비", help: "지금 깎는 제품 하나를 마친 뒤 1시간 멈추고 냉각 장치를 정비합니다(계획 정지)." },
};
export const ORDER_STATUS: Record<string, string> = { WAIT_MATERIAL: "자재 대기", IN_PROGRESS: "생산 중", SHIPPED: "출하" };

export const pct = (v: number | null | undefined, digits = 1) =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(digits)}%`;

// 제품 색(간트 차트): 범주 색 1~3을 고정 순서로. 글자는 색이 아니라 막대 안 제품 이름으로도 구분한다
export const PRODUCT_COLOR: Record<string, string> = { A: "#257de0", B: "#f47230", C: "#00b894" };

export const TRIGGER_TEXT: Record<string, string> = {
  new_lot: "새 LOT", user: "사용자 요청", breakdown: "고장", maintenance: "계획 보전",
};
export const BAR_STATUS: Record<string, string> = {
  done: "끝남", running: "가공 중", queued: "설비에 보냄(시작 전)", held: "MES 대기(다시 계획 가능)",
};
