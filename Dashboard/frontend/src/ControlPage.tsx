import { useState } from "react";
import { api, type MachineInfo } from "./api";
import { ErrorLog } from "./ErrorLog";
import { FAULT_KINDS } from "./labels";

// 제어: 고장·조짐 넣기, 주문 추가, 최근 오류·경고. 배속은 머리말에서 바꾼다.
export function ControlPage({ machines }: { machines: MachineInfo[] }) {
  return (
    <>
      <FaultForm machines={machines} />
      <OrderForm />
      <ErrorLog />
    </>
  );
}

function FaultForm({ machines }: { machines: MachineInfo[] }) {
  const [machine, setMachine] = useState(machines[0]?.id ?? "");
  const process = machines.find((m) => m.id === machine)?.process;
  const kinds = FAULT_KINDS.filter((k) => !k.process || k.process === process);
  const [kind, setKind] = useState("breakdown");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string }>();
  const chosen = kinds.find((k) => k.key === kind) ?? kinds[0];

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await api.injectFault(machine, chosen.key);
      setMsg({ ok: true, text: `${machine}에 "${chosen.label}"을 보냈습니다. 메인 화면에서 설비 상태와 지연 예상 주문을 보세요.` });
    } catch (err) {
      setMsg({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <h2>고장·조짐 넣기</h2>
      <p className="sub">
        며칠을 기다리지 않고 고장이 납기에 주는 영향을 볼 수 있습니다. 넣은 고장은 기록되어 시뮬레이터를 다시 켜도 그대로 이어집니다.
      </p>
      <form className="control" onSubmit={submit}>
        <label>설비
          <select value={machine} onChange={(e) => { setMachine(e.target.value); setKind("breakdown"); }}>
            {machines.map((m) => <option key={m.id} value={m.id}>{m.id} ({m.process})</option>)}
          </select>
        </label>
        <label>고장 종류
          <select value={chosen?.key} onChange={(e) => setKind(e.target.value)}>
            {kinds.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}
          </select>
        </label>
        <button className="primary" type="submit" disabled={busy || !machine}>보내기</button>
      </form>
      {chosen && <p className="sub" style={{ marginTop: 8 }}>{chosen.help}</p>}
      {msg && <p className={`notice${msg.ok ? "" : " error"}`} role="status">{msg.text}</p>}
    </section>
  );
}

function OrderForm() {
  const [customer, setCustomer] = useState("고객사1");
  const [product, setProduct] = useState("A");
  const [qty, setQty] = useState(50);
  const [due, setDue] = useState(2);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string }>();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const r = await api.addOrder({ customer, product, qty, due_days: due });
      setMsg({ ok: true, text: `주문 ${r.order_id}를 넣었습니다. 주문·자재·원가 화면에서 납기 예측을 보세요.` });
    } catch (err) {
      setMsg({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <h2>주문 추가</h2>
      <p className="sub">지금 공장 시각에 들어온 주문으로 처리합니다. 납기 = 지금 + 납기 일수.</p>
      <form className="control" onSubmit={submit}>
        <label>고객<input value={customer} onChange={(e) => setCustomer(e.target.value)} maxLength={40} required /></label>
        <label>제품
          <select value={product} onChange={(e) => setProduct(e.target.value)}>
            {["A", "B", "C"].map((p) => <option key={p} value={p}>샤프트 {p}</option>)}
          </select>
        </label>
        <label>수량(개)<input type="number" min={1} max={500} value={qty} onChange={(e) => setQty(Number(e.target.value))} required /></label>
        <label>납기(일)<input type="number" min={0.5} max={14} step={0.5} value={due} onChange={(e) => setDue(Number(e.target.value))} required /></label>
        <button className="primary" type="submit" disabled={busy}>주문 넣기</button>
      </form>
      {msg && <p className={`notice${msg.ok ? "" : " error"}`} role="status">{msg.text}</p>}
    </section>
  );
}
