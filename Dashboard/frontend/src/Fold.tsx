import { createContext, useContext, useState } from "react";

// 긴 표 접기: 처음엔 위에서 N줄(설정 screen.list_rows)만 보이고, 버튼으로 모두 펼친다.
// 표가 길어 아래 칸이 안 보이는 것을 막는다. N은 App이 /api/sim에서 받아 넣는다(받기 전엔 10).
export const ListRows = createContext(10);

export function useFold<T>(rows: T[]) {
  const n = useContext(ListRows);
  const [open, setOpen] = useState(false);
  const shown = open ? rows : rows.slice(0, n);
  const toggle = rows.length > n ? (
    <button className="secondary" style={{ marginTop: 14 }} aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? `위 ${n}건만 보기` : `${rows.length}건 모두 보기`}
    </button>
  ) : null;
  return { shown, toggle };
}
