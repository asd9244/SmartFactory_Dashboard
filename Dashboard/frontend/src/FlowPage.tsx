import { api, type FlowAttention, type FlowLot, type FlowOrderDetail, type FlowOverview, type FlowReason,
  type FlowStage, type FlowStageDetail } from "./api";
import { useFold } from "./Fold";
import { CAUSE, stateInfo } from "./labels";
import { href } from "./route";
import { formatHM, formatHours, formatMD } from "./time";
import { usePoll } from "./usePoll";

const POLL_MS = 5000;

// 생산 흐름(5-2, 결정 0024): 전체 흐름 → 공정 상세 → 주문 상세. path: [] | ["stage", 공정] | ["order", 주문 ID]
export function FlowPage({ path }: { path: string[] }) {
  if (path[0] === "stage" && path[1]) return <StageView process={path[1]} />;
  if (path[0] === "order" && path[1]) return <OrderView orderId={path[1]} />;
  return <Overview />;
}

const short = (material: string) => material.replace(/ ?환봉$/, "");
const lotNo = (lotId: string, orderId: string) => lotId.slice(orderId.length + 1);
const stageName = (stage: string) =>
  stage === "material" ? "자재 대기" : stage === "ship" ? "출하 대기" : stage === "shipped" ? "출하" : stage;

function reasonText(r?: FlowReason) {
  if (!r) return "";
  if (r.kind === "breakdown") return `${r.where} 고장 수리 중${r.until ? ` · ${formatHM(r.until)} 수리 완료 예상` : ""}`;
  if (r.kind === "maintenance") return `${r.where} 계획 보전 중${r.until ? ` · ${formatHM(r.until)} 완료 예상` : ""}`;
  if (r.kind === "material") return r.until ? `${short(r.where)} 입고 ${formatMD(r.until)} 예정` : `${short(r.where)} 발주 전`;
  return r.ahead ? `${r.where} 앞에 LOT ${r.ahead}개가 먼저 있습니다` : `${r.where} 차례를 기다립니다`;
}

function Status({ lot }: { lot: Pick<FlowLot, "blocked" | "risk"> }) {
  if (!lot.blocked && !lot.risk) return <span className="muted">여유 있음</span>;
  return <>{lot.blocked && <span className="tag stop">막힘</span>}{lot.risk && <span className="tag risk">지연 위험</span>}</>;
}

function Loading({ error }: { error?: string }) {
  return error ? <p className="error">연결 문제: {error}</p> : <p className="muted">불러오는 중…</p>;
}

// ---------- 1. 전체 흐름 ----------
function Overview() {
  const { data: d, error } = usePoll(api.flow, POLL_MS);
  return (
    <>
      <h1>생산 흐름</h1>
      <div className="lede">자재가 들어와 제품이 출하되기까지, 지금 어디에 무엇이 있는지</div>
      {!d ? <Loading error={error} /> : <>
        <div className="stats">
          <div className="stat"><div className="k">진행 중</div>
            <div className="v">{d.summary.orders}<small>주문</small> {d.summary.lots}<small>LOT</small></div>
            <div className="n">{d.summary.qty.toLocaleString()}개 생산 중</div></div>
          <div className="stat"><div className="k">주문부터 출하까지</div>
            <div className="v">{d.summary.avg_lead_hours?.toFixed(1) ?? "—"}<small>시간</small></div>
            <div className="n">{d.summary.wait_pct !== null ? `그중 대기 ${Math.round(d.summary.wait_pct)}% · ` : ""}최근 {d.stats_days}일 평균</div></div>
          <div className="stat"><div className="k"><span className="dot risk" />지연 위험</div>
            <div className="v">{d.summary.risk}<small>주문</small></div>
            <div className="n">예상 완료가 납기를 넘음</div></div>
          <div className="stat"><div className="k"><span className="dot stop" />막힘</div>
            <div className="v">{d.summary.blocked}<small>LOT</small></div>
            <div className="n">한 단계에서 {d.blocked_wait_hours}시간 넘게 대기</div></div>
        </div>
        {error && <p className="error small">연결 문제: {error} (마지막 값을 보여 줍니다)</p>}

        <section>
          <h2>지금 흐름<span>공정을 누르면 그 공정의 LOT 목록이 열립니다</span></h2>
          <div className="panel">
            <div className="flow">{d.stages.map((s) => <Stage key={s.key} s={s} />)}</div>
            <div className="flow-legend">
              <span><span className="sw" style={{ background: "var(--run)" }} />가공 중</span>
              <span><span className="sw" style={{ background: "var(--wait)" }} />대기</span>
              <span>숫자 = LOT 수(자재는 종류, 주문·출하는 오늘 건수)</span>
              <span>병목 = 최근 {d.stats_days}일 평균 대기가 가장 긴 공정</span>
            </div>
          </div>
        </section>

        <section>
          <h2>확인이 필요한 것<span>{d.attention.length}건</span></h2>
          <div className="panel list">
            {d.attention.length === 0
              ? <div className="empty">지금 막히거나 납기를 넘길 것으로 보이는 주문이 없습니다.</div>
              : d.attention.map((a, i) => <AttentionRow key={i} a={a} />)}
          </div>
        </section>

        <Materials d={d} />
      </>}
    </>
  );
}

function Stage({ s }: { s: FlowStage }) {
  const lotUnit = s.unit === "LOT";
  let sub: React.ReactNode = " ";
  const flags: string[] = [];
  if (s.key === "materials") {
    sub = <>입고 예정 {s.incoming}건{s.below?.map((m) => <span key={m}><br />{short(m)} 재주문점 아래</span>)}</>;
  } else if (s.key === "orders") sub = `오늘 · 출하 전 ${s.open}건`;
  else if (s.key === "material") sub = s.next_receipt ? `입고 ${formatMD(s.next_receipt)}` : s.count ? "발주 전" : " ";
  else if (s.process) {
    sub = s.count ? `가공 ${s.run} · 대기 ${s.wait}` : " ";
    for (const d of s.down ?? []) flags.push(`${d.machine} ${d.state === "BREAKDOWN" ? "수리 중" : "보전 중"}`);
    if (s.blocked) flags.push(`막힘 ${s.blocked}`);
  } else if (s.key === "ship") sub = s.count ? "다른 LOT을 기다림" : " ";
  else if (s.key === "shipped") sub = s.count ? `오늘 · ${s.late ? `늦은 출하 ${s.late}건` : "모두 납기 안"}` : "오늘";
  const total = s.run + s.wait;
  const body = (
    <>
      <div className="t"><b>{s.label}</b>{s.bottleneck && " · 병목"}</div>
      <div className="c">{s.count}{!lotUnit && <small>{s.unit}</small>}</div>
      <div className="bar">
        {lotUnit && total > 0 && <>
          {s.run > 0 && <i className="r" style={{ width: `${(100 * s.run) / total}%` }} />}
          {s.wait > 0 && <i className="w" style={{ width: `${(100 * s.wait) / total}%` }} />}
        </>}
      </div>
      <div className="s">{sub}</div>
      {flags.map((f) => <div key={f} className="flag"><span className="dot stop" />{f}</div>)}
    </>
  );
  const cls = `stage${s.count === 0 ? " ghost" : ""}${s.process ? " link" : ""}`;
  return s.process
    ? <div className={cls} role="link" tabIndex={0} onClick={() => { location.hash = href("flow", "stage", s.key); }}
           onKeyDown={(e) => { if (e.key === "Enter") location.hash = href("flow", "stage", s.key); }}>{body}</div>
    : <div className={cls}>{body}</div>;
}

function AttentionRow({ a }: { a: FlowAttention }) {
  const go = <div className="go"><a href={href("flow", "order", a.order_id)}>주문 보기 →</a></div>;
  if (a.kind === "blocked") {
    const where = a.stage === "material" ? "자재 입고를" : `${a.stage} 차례를`;
    return (
      <div className="row">
        <div className="id">{a.order_id}<small>LOT {lotNo(a.lot_id, a.order_id)} · 제품 {a.product} {a.qty}개</small></div>
        <div className="what"><span className="tag stop">막힘</span>{where} {formatHours(a.wait_hours)}째 기다리고 있습니다.<br />
          <span className="why">{reasonText(a.reason)}</span></div>
        {go}
      </div>
    );
  }
  return (
    <div className="row">
      <div className="id">{a.order_id}<small>주문 · 제품 {a.product} {a.qty}개</small></div>
      <div className="what"><span className="tag risk">지연 위험</span>납기보다 {formatHours(a.late_hours)} 늦을 것으로 예상합니다.<br />
        <span className="why">납기 {formatMD(a.due)} · 예상 완료 {formatMD(a.end)}{a.wait ? ` · ${a.wait.text}` : ""}</span></div>
      {go}
    </div>
  );
}

function Materials({ d }: { d: FlowOverview }) {
  const po = useFold(d.purchases);
  return (
    <section>
      <h2>자재<span>주황 선 = 재주문점(이 아래로 내려가면 발주)</span></h2>
      <div className="grid2">
        <div className="panel">
          {d.materials.map((m) => {
            const scale = Math.max(m.stock, m.reorder_point * 2, m.order_qty * 2, 1);
            return (
              <div className="mat" key={m.name}>
                <div className="top"><b>{m.name}</b><span className="muted">제품 {m.products.join("·")}</span></div>
                <div className="gauge" role="img" aria-label={`재고 ${m.stock}개, 재주문점 ${m.reorder_point}개`}>
                  <i style={{ width: `${Math.min(100, (100 * Math.max(0, m.stock)) / scale)}%` }} />
                  <u style={{ left: `${(100 * m.reorder_point) / scale}%` }} />
                </div>
                <div className="sub">재고 {m.stock.toLocaleString()}개 · 재주문점 {m.reorder_point}개
                  {m.stock < m.reorder_point && <span className="risk-text"> 아래</span>}
                  {m.incoming.map((x, i) => <span key={i}> · 입고 예정 {x.qty}개 {formatMD(x.due)}</span>)}</div>
              </div>
            );
          })}
        </div>
        <div className="panel">
          <table>
            <thead><tr><th>발주</th><th>자재</th><th className="num">수량</th><th>입고</th></tr></thead>
            <tbody>
              {po.shown.map((p) => (
                <tr key={p.po_id}>
                  <td>{p.po_id}</td><td>{short(p.material)}</td><td className="num">{p.qty}</td>
                  <td className={p.received ? "muted" : ""}>{p.received ? `${formatMD(p.received)} 입고` : `${formatMD(p.due)} 예정`}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {po.toggle}
        </div>
      </div>
    </section>
  );
}

// ---------- 2. 공정 상세 ----------
function StageView({ process }: { process: string }) {
  const { data: d, error } = usePoll(() => api.flowStage(process), POLL_MS, [process]);
  return (
    <>
      <div className="crumb"><a href={href("flow")}>생산 흐름</a> / {process}</div>
      <h1>{process}</h1>
      {!d ? <Loading error={error} /> : <StageBody d={d} />}
    </>
  );
}

function StageBody({ d }: { d: FlowStageDetail }) {
  const down = d.machines.filter((m) => m.down);
  const waitQty = d.waiting.reduce((a, w) => a + w.qty, 0);
  const waitFold = useFold(d.waiting);
  const doneFold = useFold(d.done_today);
  return (
    <>
      <div className="lede">
        {d.machines.map((m) => m.machine).join(", ")} · {d.machines.length}대
        {d.bottleneck && ` · 지금 이 공장의 병목(최근 ${d.stats_days}일 평균 대기가 가장 긴 공정)`}
      </div>
      <div className="stats">
        <div className="stat"><div className="k">설비 상태</div>
          {down.length > 0 ? <>
            <div className="v" style={{ color: "var(--stop)" }}>
              {down.length === d.machines.length && down.length === 1
                ? (down[0].down!.state === "BREAKDOWN" ? "고장 수리 중" : "계획 보전 중") : `${down.length}대 멈춤`}</div>
            <div className="n">{down.map((m) => `${m.machine}${m.cause ? ` ${CAUSE[m.cause] ?? m.cause}` : ""} · ${m.since ? formatHM(m.since) : ""} 정지${m.down!.until ? ` · ${formatHM(m.down!.until)} 완료 예상` : ""}`).join(" / ")}</div>
          </> : <>
            <div className="v">정상</div>
            <div className="n">{d.machines.map((m) => `${m.machine} ${stateInfo(m.state).label}`).join(" · ")}</div>
          </>}
        </div>
        <div className="stat"><div className="k">기다리는 LOT</div>
          <div className="v">{d.waiting.length}<small>LOT</small></div><div className="n">{waitQty}개</div></div>
        <div className="stat"><div className="k">평균 대기 (최근 {d.stats_days}일)</div>
          <div className="v">{d.stats.avg_wait_hours?.toFixed(1) ?? "—"}<small>시간</small></div>
          <div className="n">{d.stats.others_avg_wait_hours !== null ? `다른 공정 평균 ${d.stats.others_avg_wait_hours.toFixed(1)}시간` : ""}</div></div>
        <div className="stat"><div className="k">평균 가공 (최근 {d.stats_days}일)</div>
          <div className="v">{d.stats.avg_run_hours?.toFixed(1) ?? "—"}<small>시간</small></div>
          <div className="n">LOT 하나 · {d.stats.n}LOT 기준</div></div>
      </div>

      {d.running.length > 0 && (
        <section>
          <h2>지금 가공 중</h2>
          <div className="panel table-wrap">
            <table>
              <thead><tr><th>LOT</th><th>제품</th><th className="num">수량</th><th>설비</th><th>시작</th><th>진행</th><th>끝 예상</th></tr></thead>
              <tbody>
                {d.running.map((r) => (
                  <tr key={r.lot_id}>
                    <td><a href={href("flow", "order", r.order_id)}><b>{r.lot_id}</b></a></td><td>{r.product}</td>
                    <td className="num">{r.qty}</td><td>{r.machine}</td><td>{formatMD(r.start)}</td>
                    <td><span className="progress"><span className="track"><span className="fill" style={{ width: `${(100 * r.produced) / r.qty}%` }} /></span>{r.produced}/{r.qty}</span></td>
                    <td>{r.forecast_end ? formatMD(r.forecast_end) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <section>
        <h2>기다리는 LOT<span>스케줄러가 정한 순서</span></h2>
        <div className="panel table-wrap">
          {d.waiting.length === 0 ? <div className="list"><div className="empty">기다리는 LOT이 없습니다.</div></div> : (<>
            <table>
              <thead><tr><th>순서</th><th>LOT</th><th>제품</th><th className="num">수량</th><th>설비</th>
                <th className="num">기다린 시간</th><th>납기</th><th>상태</th></tr></thead>
              <tbody>
                {waitFold.shown.map((w, i) => (
                  <tr key={w.lot_id}>
                    <td>{i + 1}</td>
                    <td><a href={href("flow", "order", w.order_id)}><b>{w.lot_id}</b></a></td><td>{w.product}</td>
                    <td className="num">{w.qty}</td><td>{w.machine}</td>
                    <td className="num">{w.blocked ? <b>{formatHours(w.wait_hours)}</b> : formatHours(w.wait_hours)}</td>
                    <td>{formatMD(w.due)}</td><td><Status lot={w} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {waitFold.toggle}
          </>)}
        </div>
      </section>

      <section>
        <h2>오늘 끝낸 LOT<span>{d.done_today.length}개</span></h2>
        <div className="panel table-wrap">
          {d.done_today.length === 0 ? <div className="list"><div className="empty">오늘 끝낸 LOT이 아직 없습니다.</div></div> : (<>
            <table>
              <thead><tr><th>LOT</th><th>제품</th><th className="num">수량</th><th>설비</th><th>시작</th><th>끝</th>
                <th className="num">걸린 시간</th><th className="num">셋업</th>{d.seq === 4 && <th className="num">합격 / 불량</th>}</tr></thead>
              <tbody>
                {doneFold.shown.map((r) => (
                  <tr key={r.lot_id}>
                    <td><a href={href("flow", "order", r.order_id)}>{r.lot_id}</a></td><td>{r.product}</td>
                    <td className="num">{r.qty}</td><td>{r.machine}</td>
                    <td>{r.start ? formatHM(r.start) : "—"}</td><td>{formatHM(r.done)}</td>
                    <td className="num">{r.hours !== null ? formatHours(r.hours) : "—"}</td>
                    <td className={`num${r.setup_min === null ? " muted" : ""}`}>{r.setup_min === null ? "없음" : `${Math.round(r.setup_min)}분`}</td>
                    {d.seq === 4 && <td className="num">{r.good} / {r.bad}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
            {doneFold.toggle}
          </>)}
        </div>
      </section>
    </>
  );
}

// ---------- 3. 주문 상세 ----------
function OrderView({ orderId }: { orderId: string }) {
  const { data: d, error } = usePoll(() => api.flowOrder(orderId), POLL_MS, [orderId]);
  return (
    <>
      <div className="crumb"><a href={href("flow")}>생산 흐름</a> / 주문 {orderId}</div>
      {!d ? <><h1>주문 {orderId}</h1><Loading error={error} /></> : <OrderBody d={d} />}
    </>
  );
}

function OrderBody({ d }: { d: FlowOrderDetail }) {
  const o = d.order;
  const days = (new Date(o.due).getTime() - new Date(o.created).getTime()) / 86400000;
  const now = [...new Set(d.lots.map((l) => (l.stage === "shipped" ? "" : l.running ? l.stage : stageName(l.stage) + (l.stage === "material" || l.stage === "ship" ? "" : " 대기"))))].filter(Boolean);
  const made = d.lots.reduce((a, l) => a + l.qty, 0);
  return (
    <>
      <h1>주문 {o.order_id}
        {d.risk && <span className="tag risk" style={{ fontSize: 14, verticalAlign: 5, marginLeft: 10 }}>지연 위험</span>}
        {o.shipped && <span className="tag plain" style={{ fontSize: 14, verticalAlign: 5, marginLeft: 10 }}>출하 완료</span>}
      </h1>
      <div className="lede">{o.customer} · {formatMD(o.created)} 접수({o.source === "manual" ? "제어 화면에서 넣은 주문" : "ERP 주문"}, 납기 {days.toFixed(1).replace(/\.0$/, "")}일)
        {o.allocated > 0 && ` · 완제품 재고에서 ${o.allocated}개를 먼저 채움`}</div>
      <div className="facts">
        <div><div className="k">제품</div><div className="v">{o.product} · {o.qty}개</div></div>
        <div><div className="k">LOT</div><div className="v">{d.lots.length}개{made !== o.qty && <span className="muted" style={{ fontSize: 13, fontWeight: 400 }}> · {made}개 생산</span>}</div></div>
        <div><div className="k">납기</div><div className="v">{formatMD(o.due)}</div></div>
        {o.shipped
          ? <div><div className="k">출하</div><div className="v" style={{ color: o.shipped > o.due ? "var(--stop)" : undefined }}>{formatMD(o.shipped)}</div></div>
          : <div><div className="k">예상 완료</div><div className="v" style={{ color: d.risk ? "var(--risk)" : undefined }}>
              {d.forecast_end ? formatMD(d.forecast_end) : "—"}</div></div>}
        <div><div className="k">지금 단계</div><div className="v">{o.shipped ? "출하" : now.join(" · ") || "—"}</div></div>
      </div>

      {d.lots.length > 0 && <>
        <section>
          <h2>지나온 길과 남은 계획</h2>
          <div className="panel timeline">
            <Timeline d={d} />
            <div className="flow-legend" style={{ padding: "6px 0 0" }}>
              <span><span className="sw" style={{ background: "var(--run)" }} />실제</span>
              <span><span className="sw" style={{ background: "#fff", border: "1px dashed var(--run)", height: 8 }} />예상(다시 계획하면 바뀜)</span>
              <span><span className="sw" style={{ background: "var(--wait)" }} />대기</span>
              <span><span className="sw" style={{ background: "var(--stop)" }} />막힌 대기({d.blocked_wait_hours}시간 넘게)</span>
            </div>
          </div>
        </section>
        <section>
          <h2>단계별 기록</h2>
          <div className="panel table-wrap"><StepTable d={d} /></div>
        </section>
      </>}
    </>
  );
}

function StepTable({ d }: { d: FlowOrderDetail }) {
  const nowMs = new Date(d.now).getTime();
  const cell = (l: FlowOrderDetail["lots"][number], seq: number) => {
    const s = l.steps.find((x) => x.seq === seq);
    if (!s) return <td key={l.lot_id} className="muted">{l.stage === "material" ? "자재 대기" : "—"}</td>;
    const qc = seq === d.processes.length && (s.good + s.bad > 0) ? ` · 합격 ${s.good} / 불량 ${s.bad}` : "";
    if (s.done) return <td key={l.lot_id}>{s.machine} · {formatMD(s.start ?? s.done)} ~ {formatHM(s.done)}{qc}</td>;
    if (s.start) return <td key={l.lot_id}>{s.machine} · {formatMD(s.start)} ~ 가공 중 {s.produced}/{s.qty}{s.forecast_end ? ` · ${formatHM(s.forecast_end)} 끝 예상` : ""}</td>;
    const waited = s.ready ? (nowMs - new Date(s.ready).getTime()) / 3600000 : null;
    return (
      <td key={l.lot_id} className={s.blocked ? "" : "muted"}>
        {s.blocked && <span className="tag stop">막힘</span>}
        {waited !== null ? `대기 ${formatHours(waited)}째 · ` : ""}
        {s.blocked && l.reason ? `${reasonText(l.reason)} · ` : ""}
        {s.machine}{s.forecast_start ? ` ${formatMD(s.forecast_start)} 시작 예상` : ""}
      </td>
    );
  };
  return (
    <table>
      <thead><tr><th>단계</th>{d.lots.map((l) => <th key={l.lot_id}>LOT {lotNo(l.lot_id, d.order.order_id)} · {l.qty}개{l.lot_kind === "makeup" ? " (보충)" : ""}</th>)}</tr></thead>
      <tbody>
        <tr><td>자재 출고</td>{d.lots.map((l) => (
          <td key={l.lot_id} className={l.issued ? "" : "muted"}>
            {l.issued ? `${formatMD(l.issued)} · ${l.material_lot ?? ""}` : `대기 중 · ${reasonText(l.reason)}`}</td>))}</tr>
        {d.processes.map((p, i) => <tr key={p}><td>{p}</td>{d.lots.map((l) => cell(l, i + 1))}</tr>)}
      </tbody>
    </table>
  );
}

// 주문 하나의 시간 띠: 실제(진한 막대), 예상(점선 막대), 대기(회색 선, 막히면 빨강), 지금·납기·완료 예상
function Timeline({ d }: { d: FlowOrderDetail }) {
  const ms = (s: string) => new Date(s).getTime();
  const now = ms(d.now);
  const times = [ms(d.order.created), ms(d.order.due), now];
  if (d.forecast_end) times.push(ms(d.forecast_end));
  if (d.order.shipped) times.push(ms(d.order.shipped));
  for (const l of d.lots) for (const s of l.steps) {
    for (const t of [s.start, s.done, s.forecast_end, s.forecast_start]) if (t) times.push(ms(t));
  }
  const H = 3600000;
  const t0 = Math.min(...times) - 1 * H;
  const t1 = Math.max(...times) + Math.max(3 * H, (Math.max(...times) - t0) * 0.12);   // 오른쪽에 글자 자리
  const W = 1180, X0 = 150, X1 = 1150, ROW = 60, TOP = 50;
  const x = (t: number) => X0 + ((t - t0) / (t1 - t0)) * (X1 - X0);
  const rows = d.lots.length + 1;
  const bottom = TOP + rows * ROW;
  const span = (t1 - t0) / H;
  const step = (span <= 30 ? 6 : span <= 80 ? 12 : span <= 200 ? 24 : 48) * H;
  const KST = 9 * H;
  const ticks: number[] = [];
  for (let t = Math.ceil((t0 + KST) / step) * step - KST; t <= t1; t += step) ticks.push(t);
  const blockedMs = d.blocked_wait_hours * H;
  const ink = "#18181b", ink2 = "#52525b", wait = "#d4d4d8", stop = "#b91c1c", risk = "#b45309", run = "#27272a";
  const endT = d.order.shipped ? ms(d.order.shipped) : d.forecast_end ? ms(d.forecast_end) : null;
  const lateH = endT !== null ? (endT - ms(d.order.due)) / H : 0;
  const issues = [...new Map(d.lots.filter((l) => l.issued).map((l) => [l.issued!, l])).values()];

  return (
    <svg viewBox={`0 0 ${W} ${bottom + 34}`} fontSize={13} role="img" aria-label={`주문 ${d.order.order_id}의 단계별 시간`}>
      <g stroke="#f0efee">{ticks.map((t) => <line key={t} x1={x(t)} x2={x(t)} y1={TOP - 20} y2={bottom} />)}</g>
      <g fill={ink2} fontSize={12}>{ticks.map((t, i) => {
        const label = formatMD(t);
        return <text key={t} x={x(t)} y={bottom + 22} textAnchor="middle">{i === 0 || label.endsWith("00:00") || step >= 24 * H ? label.replace(":00", "시") : label.slice(6).replace(":00", "시")}</text>;
      })}</g>
      {/* 자재·주문 줄 */}
      <text x={0} y={TOP + 26} fill={ink} fontWeight={600}>자재·주문</text>
      <circle cx={x(ms(d.order.created))} cy={TOP + 21} r={4.5} fill={ink} />
      <text x={x(ms(d.order.created)) + 10} y={TOP + 26} fill={ink2}>접수 {formatMD(d.order.created)}</text>
      {issues.map((l) => (
        <g key={l.lot_id}>
          <rect x={x(ms(l.issued!)) - 3} y={TOP + 16} width={6} height={10} rx={1} fill={ink} />
          <text x={x(ms(l.issued!)) + 8} y={TOP + 44} fill={ink2} fontSize={12}>자재 출고 {formatHM(l.issued!)}{l.material_lot ? ` (${l.material_lot})` : ""}</text>
        </g>
      ))}
      {d.lots.map((l, i) => {
        const y = TOP + (i + 1) * ROW + 10;   // 막대 위쪽
        const cy = y + 11;
        const parts: React.ReactNode[] = [];
        if (l.stage === "material") {
          const late = now - ms(l.created) > blockedMs;
          parts.push(<line key="mw" x1={x(ms(l.created))} x2={x(now)} y1={cy} y2={cy} stroke={late ? stop : wait} strokeWidth={3} />);
          parts.push(<text key="mwt" x={x(ms(l.created))} y={y - 6} fill={late ? stop : ink2} fontSize={12}>자재 대기 · {reasonText(l.reason)}</text>);
        }
        let lastEnd: number | null = null;
        for (const s of l.steps) {
          const ready = s.ready ? ms(s.ready) : null;
          // 실제 대기: 시작 가능해진 때부터 시작(아직이면 지금)까지. 막힘 기준을 넘으면 빨강
          if (ready !== null) {
            const until = s.start ? ms(s.start) : now;
            const bad = s.start ? until - ready > blockedMs : s.blocked;
            if (until > ready) parts.push(<line key={`w${s.seq}`} x1={x(ready)} x2={x(until)} y1={cy} y2={cy} stroke={bad ? stop : wait} strokeWidth={3} />);
            if (!s.start && bad) parts.push(<text key={`wt${s.seq}`} x={x(ready) + 4} y={y - 6} fill={stop} fontSize={12}>{s.process} 대기 {formatHours((now - ready) / H)}</text>);
          }
          // 실제 가공
          if (s.start) {
            const a = ms(s.start), b = s.done ? ms(s.done) : now;
            parts.push(<rect key={`r${s.seq}`} x={x(a)} y={y} width={Math.max(2, x(b) - x(a))} height={22} rx={4} fill={run} />);
            if (x(b) - x(a) > 34) parts.push(<text key={`rt${s.seq}`} x={x(a) + 7} y={y + 16} fill="#fff" fontSize={12}>{s.process}</text>);
            lastEnd = b;
          }
          // 남은 계획(예상): 가공 중이면 지금부터, 아니면 예상 시작부터. 그 앞 빈 시간은 점선 대기
          if (!s.done && s.forecast_end) {
            const a = s.start ? now : ms(s.forecast_start ?? d.now), b = ms(s.forecast_end);
            const from = Math.max(now, lastEnd ?? now);
            if (!s.start && a > from) parts.push(<line key={`fw${s.seq}`} x1={x(from)} x2={x(a)} y1={cy} y2={cy} stroke={wait} strokeWidth={3} strokeDasharray="2 4" />);
            parts.push(<rect key={`f${s.seq}`} x={x(a)} y={y} width={Math.max(2, x(b) - x(a))} height={22} rx={4} fill="#fff" fillOpacity={s.start ? 0 : 1} stroke={run} strokeDasharray="4 3" />);
            if (!s.start && x(b) - x(a) > 34) parts.push(<text key={`ft${s.seq}`} x={x(a) + 7} y={y + 16} fill={run} fontSize={12}>{s.process}</text>);
            lastEnd = b;
          }
        }
        if (l.stage === "ship" && lastEnd !== null && endT !== null && endT > lastEnd) {
          parts.push(<line key="sw" x1={x(lastEnd)} x2={x(endT)} y1={cy} y2={cy} stroke={wait} strokeWidth={3} strokeDasharray="2 4" />);
          parts.push(<text key="swt" x={x(lastEnd) + 6} y={y + 40} fill={ink2} fontSize={12}>다른 LOT을 기다려 함께 출하</text>);
        }
        return (
          <g key={l.lot_id}>
            <text x={0} y={cy + 4} fill={ink} fontWeight={600}>LOT {lotNo(l.lot_id, d.order.order_id)}</text>
            <text x={0} y={cy + 20} fill={ink2} fontSize={12}>{l.qty}개{l.lot_kind === "makeup" ? " · 보충" : ""}</text>
            {parts}
          </g>
        );
      })}
      {/* 지금, 납기, 완료 */}
      {!d.order.shipped && <>
        <line x1={x(now)} x2={x(now)} y1={TOP - 22} y2={bottom} stroke={ink} strokeWidth={1.5} />
        <text x={x(now) + 6} y={TOP - 26} fill={ink} fontWeight={600} fontSize={12}>지금 {formatHM(d.now)}</text>
      </>}
      <line x1={x(ms(d.order.due))} x2={x(ms(d.order.due))} y1={TOP - 22} y2={bottom} stroke={risk} strokeWidth={1.5} strokeDasharray="5 4" />
      <text x={x(ms(d.order.due)) + 6} y={TOP - 8} fill={risk} fontSize={12}>납기 {formatHM(d.order.due)}</text>
      {endT !== null && (
        <g>
          <path d={`M ${x(endT)} ${TOP + 14} l 7 7 l -7 7 l -7 -7 z`} fill={lateH > 0 ? risk : ink} />
          <text x={x(endT) + 12} y={TOP + 26} fill={lateH > 0 ? risk : ink2} fontSize={12} textAnchor={x(endT) > X1 - 220 ? "end" : "start"}
                dx={x(endT) > X1 - 220 ? -24 : 0}>
            {d.order.shipped ? "출하" : "완료 예상"} {formatMD(new Date(endT).toISOString())}
            {lateH > 0 ? ` (${formatHours(lateH)} 늦음)` : ""}
          </text>
        </g>
      )}
    </svg>
  );
}
