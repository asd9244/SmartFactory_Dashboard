// 공장 시각 표시. 서버가 +09:00이 붙은 공장 시각을 주므로 그 시간대로 그대로 보여 준다.
const fmt = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hour12: false,
});
const fmtShort = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
});
export const formatFactoryTime = (iso: string | number) => fmt.format(new Date(iso));
export const formatShort = (iso: string | number) => fmtShort.format(new Date(iso));
