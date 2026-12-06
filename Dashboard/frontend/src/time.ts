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

// 생산 흐름 화면용 짧은 표시: "12/03 14:20", "14:20", 시간 길이 "7.4시간"/"40분"
const parts = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
});
const pick = (iso: string | number) => {
  const p = Object.fromEntries(parts.formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
  return { md: `${p.month}/${p.day}`, hm: `${p.hour === "24" ? "00" : p.hour}:${p.minute}` };
};
export const formatMD = (iso: string | number) => { const p = pick(iso); return `${p.md} ${p.hm}`; };
export const formatHM = (iso: string | number) => pick(iso).hm;
export const formatHours = (h: number) => (h < 1 ? `${Math.round(h * 60)}분` : `${h.toFixed(1)}시간`);
