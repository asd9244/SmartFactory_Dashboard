import { useState } from "react";
import { api } from "./api";
import { ORDER_STATUS } from "./labels";
import { Margin } from "./MainPage";
import { formatShort } from "./time";
import { usePoll } from "./usePoll";

const ORDER_ROWS = 10;   // 주문 표는 처음에 최근 주문 이만큼만 보여 준다(아래 칸이 보이게)
const POLL_MS = 3000;
const won = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v).toLocaleString("ko-KR")}원`);

// 주문·자재·원가: 주문과 납기 예측, 환봉 재고와 발주, 완제품 재고, 단위당 원가
export function OrdersPage() {
  const orders = usePoll(() => api.orders(200), POLL_MS);
  const stock = usePoll(() => api.stock(), POLL_MS);
  const [days, setDays] = useState(7);
  const [allOrders, setAllOrders] = useState(false);
  const orderRows = orders.data ?? [];
  const shown = allOrders ? orderRows : orderRows.slice(0, ORDER_ROWS);
  const costs = usePoll(() => api.costs(days), POLL_MS * 2, [days]);
  const error = orders.error ?? stock.error ?? costs.error;

  return (
    <>
      {error && <p className="error">연결 문제: {error}</p>}
      <section className="card">
        <h2>주문</h2>
        <p className="sub">
          매일 08:00에 주문이 들어옵니다. 만드는 수량 = 주문 수량 − 여유 재고에서 끌어 쓴 수량 + 여유 수량 2%.
          양품이 주문 수량만큼 모이면 출하합니다. 여유 = 납기 − (출하 시각 또는 예상 완료).
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>주문</th><th>고객</th><th>제품</th><th className="num">주문</th><th className="num">재고 사용</th>
                <th className="num">생산</th><th className="num">양품</th><th>상태</th><th>납기</th><th>출하 · 예상 완료</th>
                <th className="num">여유</th><th>늦는 이유</th></tr>
            </thead>
            <tbody>
              {shown.map((o) => (
                <tr key={o.order_id}>
                  <td className="mono">{o.order_id}{o.source === "manual" && <span className="muted small"> 추가</span>}</td>
                  <td>{o.customer}</td>
                  <td>{o.product}</td>
                  <td className="num">{o.qty}</td>
                  <td className="num">{o.allocated || "—"}</td>
                  <td className="num">{o.make_qty}</td>
                  <td className="num">{o.good}</td>
                  <td>{ORDER_STATUS[o.status]}</td>
                  <td className="small">{formatShort(o.due_ts)}</td>
                  <td className="small">
                    {o.shipped_ts ? `출하 ${formatShort(o.shipped_ts)}` : o.predicted_end ? `예상 ${formatShort(o.predicted_end)}` : "—"}
                  </td>
                  <td className="num"><Margin hours={o.margin_hours} /></td>
                  <td className="small">{o.wait ? `${o.wait.text} (${o.wait.hours.toFixed(1)}시간)` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {orderRows.length > ORDER_ROWS && (
          <button className="secondary" style={{ marginTop: 14 }} aria-expanded={allOrders}
                  onClick={() => setAllOrders(!allOrders)}>
            {allOrders ? `최근 ${ORDER_ROWS}건만 보기` : `${orderRows.length}건 모두 보기`}
          </button>
        )}
      </section>

      <div className="grid2" style={{ marginTop: 16 }}>
        <section className="card">
          <h2>자재(환봉) 재고</h2>
          <p className="sub">재고 위치 = 재고 + 입고 예정 − 자재 대기 수량. 재주문점(세로선) 아래로 떨어지면 발주합니다.</p>
          <table>
            <thead><tr><th>자재</th><th className="num">재고</th><th className="num">입고 예정</th>
              <th className="num">자재 대기</th><th>재고 위치</th><th className="num">단가</th></tr></thead>
            <tbody>
              {(stock.data?.materials ?? []).map((m) => {
                const max = Math.max(m.reorder_point * 2.5, m.position, 1);
                return (
                  <tr key={m.material}>
                    <td>{m.material}</td>
                    <td className="num">{m.stock}</td>
                    <td className="num">{m.on_order}</td>
                    <td className={`num${m.waiting ? " alert" : ""}`}>{m.waiting}</td>
                    <td title={`재고 위치 ${m.position} / 재주문점 ${m.reorder_point} / 발주량 ${m.order_qty}, 리드타임 ${m.lead_days}일`}>
                      <span className="meter" role="img" aria-label={`재고 위치 ${m.position}, 재주문점 ${m.reorder_point}`}>
                        <span style={{ width: `${Math.max(0, Math.min(1, m.position / max)) * 100}%` }} />
                        <i style={{ left: `${(m.reorder_point / max) * 100}%` }} />
                      </span>
                      <span className="small"> {m.position} / {m.reorder_point}</span>
                    </td>
                    <td className="num">{won(m.unit_cost)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <h3>발주 (최근 30건)</h3>
          <table>
            <thead><tr><th>발주(환봉 LOT)</th><th>자재</th><th className="num">수량</th><th>발주</th><th>입고</th></tr></thead>
            <tbody>
              {(stock.data?.purchases ?? []).map((p) => (
                <tr key={p.po_id}>
                  <td className="mono">{p.po_id}</td>
                  <td>{p.material}</td>
                  <td className="num">{p.qty}</td>
                  <td className="small">{formatShort(p.ordered_ts)}</td>
                  <td className="small">{p.received_ts ? formatShort(p.received_ts) : `예정 ${formatShort(p.due_ts)}`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="card">
          <h2>완제품 재고</h2>
          <p className="sub">출하 대기 = 출하 전 주문에 모인 양품. 여유 재고 = 여유 수량에서 남은 양품(다음 주문에 먼저 씁니다).</p>
          <table>
            <thead><tr><th>제품</th><th className="num">출하 대기</th><th className="num">여유 재고</th></tr></thead>
            <tbody>
              {(stock.data?.finished ?? []).map((f) => (
                <tr key={f.product}><td>{f.product}</td><td className="num">{f.waiting_shipment}</td><td className="num">{f.free}</td></tr>
              ))}
            </tbody>
          </table>

          <h2 style={{ marginTop: 20 }}>단위당 원가</h2>
          <div className="filters">
            <div className="seg" role="group" aria-label="원가 기간">
              {[7, 30].map((d) => (
                <button key={d} className={days === d ? "active" : ""} aria-pressed={days === d} onClick={() => setDays(d)}>최근 {d}일</button>
              ))}
            </div>
          </div>
          <p className="sub">그 기간에 검사를 모두 마친 LOT 기준. 가공비 = 설비 시간당 비용 × (가공 + 셋업 시간). 불량 손실 = 불량품에 든 비용을 양품에 나눠 얹은 몫.</p>
          <table>
            <thead><tr><th>제품</th><th className="num">재료비</th><th className="num">가공비</th><th className="num">불량 손실</th>
              <th className="num">단위당 원가</th><th className="num">양품/투입</th></tr></thead>
            <tbody>
              {(costs.data ?? []).map((c) => (
                <tr key={c.product}>
                  <td>{c.product}</td>
                  <td className="num">{won(c.material)}</td>
                  <td className="num">{won(c.processing)}</td>
                  <td className="num">{won(c.defect_loss)}</td>
                  <td className="num strong">{won(c.unit_cost)}</td>
                  <td className="num">{c.good}/{c.started}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {costs.data && costs.data.length === 0 && <p className="sub">아직 검사를 다 마친 LOT이 없습니다.</p>}
        </section>
      </div>
    </>
  );
}
