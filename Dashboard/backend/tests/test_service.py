"""MES·ERP 처리(service.py)를 실제 DB에 붙여 시험한다. TEST_DATABASE_URL이 있을 때만 돈다."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from conftest import ADMIN_URL, fresh_db

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL 없음: DB 시험 건너뜀")

if ADMIN_URL:
    import psycopg

    from backend import erp
    from backend.repo import PgRepo
    from backend.service import MesService
    from simulator import config

    REAL = config.load()
    # 주문 시각 외의 것을 보는 시험은 그날 주문이 08:00에 한꺼번에 들어오는 설정으로 한다(시간대를 1분으로)
    CFG = config.parse({**REAL.raw, "orders": {**REAL.raw["orders"], "hours": ["08:00", "08:01"]}})
    T0 = CFG.start_time
    OID = f"M{T0:%Y%m%d}"   # 그날 첫 주문 번호 앞부분(시뮬레이션 0시 = 과거 데이터 시작일)
    TABLES = "machine_event, work_order, product_lot, purchase_order, customer_order, sim_clock, sim_truth, schedule_run"
    # 2·3일차 MES 시험은 그때 방식(만든 순서대로 바로 다 보냄)으로 한다. 5일차 방식은 아래 hold 시험
    CFG_FIFO = config.parse({**CFG.raw, "scheduling": {"method": "fifo"}})


class FakeCommander:
    def __init__(self, fail_after=None):
        self.sent, self.fail_after = [], fail_after

    def send_work_order(self, machine_id, payload):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise ConnectionError("브로커 끊김")
        self.sent.append((machine_id, payload))


@pytest.fixture(scope="module")
def db():
    with fresh_db("factory_test_svc") as url:
        repo = PgRepo(url, last_seq=len(CFG.processes))
        yield url, repo
        repo.close()


@pytest.fixture
def env(db):
    url, repo = db
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(f"TRUNCATE {TABLES}")
    cmd = FakeCommander()
    return url, repo, cmd, MesService(CFG_FIFO, repo, cmd)


@pytest.fixture
def hold(db):
    url, repo = db
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(f"TRUNCATE {TABLES}")
    cmd = FakeCommander()
    return url, repo, cmd, MesService(CFG, repo, cmd)


def sql(url, q, args=()):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(q, args)
        return cur.fetchall() if cur.description else None


_seq = [0]


def event(url, minute, machine, type_, **data):
    _seq[0] += 1
    sql(url, "INSERT INTO machine_event (ts, machine_id, event_type, event_id, wo_id, lot_id, data) "
             "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (CFG.factory_time(minute), machine, type_, f"e{_seq[0]}", data.get("wo_id"), data.get("lot_id"),
         json.dumps(data, ensure_ascii=False)))


def inspect_lot(url, lot_id, qty, fail=0, minute=100.0):
    """LOT 검사 결과를 넣는다(앞쪽 fail개 불합격)."""
    for i in range(qty):
        event(url, minute + i * 0.01, "Q-01", "part_done", wo_id=f"{lot_id}-4", lot_id=lot_id, piece=i + 1,
              product="A", cycle_min=1, diameter=20.0, **{"pass": i >= fail})


def test_initial_stock_and_daily_orders_once(env):
    url, repo, cmd, svc = env
    svc.tick(T0 - timedelta(minutes=1))
    assert sql(url, "SELECT count(*) FROM customer_order")[0][0] == 0
    assert sorted(sql(url, "SELECT po_id, qty FROM purchase_order WHERE received_ts IS NOT NULL")) == \
        [("PO-CS-0000", 1000), ("PO-SS-0000", 600)]
    svc.tick(T0)
    svc.tick(T0 + timedelta(minutes=5))                     # 같은 날 다시 불러도 또 내지 않는다
    _, day0 = erp.orders_for_day(CFG, 0)
    assert sorted(r[0] for r in sql(url, "SELECT order_id FROM customer_order")) == [o.order_id for o in day0]
    # LOT 수량 = 주문 수량 + 여유 2%(올림)
    for o in day0:
        assert sql(url, "SELECT sum(qty) FROM product_lot WHERE order_id = %s", (o.order_id,))[0][0] == \
            erp.make_qty(o.qty, 0.02)


def test_orders_arrive_one_by_one_during_the_day(db):
    """실제 설정: 주문마다 08:00~18:00 안의 제 시각에 들어온다. 시각이 지난 주문만, 한 번씩."""
    url, repo = db
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(f"TRUNCATE {TABLES}")
    svc = MesService(config.parse({**REAL.raw, "scheduling": {"method": "fifo"}}), repo, FakeCommander())
    _, day0 = erp.orders_for_day(REAL, 0)
    seen = []
    for k in range(0, 11 * 60, 10):                         # 08:00부터 10분마다
        now = T0 + timedelta(minutes=k)
        svc.tick(now)
        got = sql(url, "SELECT order_id, created_ts FROM customer_order ORDER BY order_id")
        assert [r[0] for r in got] == [o.order_id for o in day0 if o.created_ts <= now]
        assert all(r[1] == o.created_ts for r, o in zip(got, day0))   # 들어온 시각 = 주문 시각
        seen.append(len(got))
    assert seen[0] < len(day0) and seen[-1] == len(day0)    # 한꺼번에가 아니라 낮 동안 나눠 들어온다
    assert len(set(seen)) > 3
    # 백엔드를 다시 켜도(새 서비스) 이미 낸 주문을 또 내지 않는다
    again = MesService(config.parse({**REAL.raw, "scheduling": {"method": "fifo"}}), repo, FakeCommander())
    assert again.release_due_orders(T0 + timedelta(hours=11)) == 0


def test_catch_up_missed_days(env):
    url, repo, cmd, svc = env
    svc.tick(T0 + timedelta(days=2, hours=1))
    n = sum(len(erp.orders_for_day(CFG, d)[1]) for d in range(3))
    assert sql(url, "SELECT count(*) FROM customer_order")[0][0] == n


def test_lots_get_material_and_work_orders_and_are_dispatched(env):
    url, repo, cmd, svc = env
    svc.tick(T0)
    lots = sql(url, "SELECT lot_id, material_lot, issued_ts FROM product_lot")
    assert lots and all(m and m.startswith("PO-") and t is not None for _, m, t in lots)   # 처음 재고로 충분
    assert len(cmd.sent) == 4 * len(lots)
    for machine, payload in cmd.sent:
        assert payload["machine"] == machine and payload["material_lot"].startswith("PO-")
    stock = repo.material_status()
    used = sql(url, "SELECT material, sum(qty) FROM product_lot GROUP BY 1")
    for mat, q in used:
        assert stock[mat]["stock"] == CFG.raw["materials"][mat]["initial"] - q


def test_lot_waits_for_material_then_reorder_and_receipt(env):
    url, repo, cmd, svc = env
    svc.tick(T0 - timedelta(minutes=1))
    sql(url, "UPDATE purchase_order SET qty = 10 WHERE po_id = 'PO-SS-0000'")    # 스테인리스 재고를 10개로
    t = T0 + timedelta(hours=1)
    svc.add_order(t, "고객사9", "C", 60, 3)
    svc.tick(t)
    waiting = sql(url, "SELECT lot_id FROM product_lot WHERE material = '스테인리스 환봉' AND issued_ts IS NULL")
    assert waiting                                                    # 재고 10개로는 LOT을 시작할 수 없다
    po = sql(url, "SELECT po_id, qty, due_ts FROM purchase_order WHERE received_ts IS NULL AND material = '스테인리스 환봉'")
    assert po and po[0][0] == "PO-SS-0001" and po[0][1] == 300 and po[0][2] == t + timedelta(days=2)
    svc.tick(t + timedelta(days=2))                                   # 입고 -> 자재를 내주고 계획
    left = sql(url, "SELECT count(*) FROM product_lot WHERE material = '스테인리스 환봉' AND issued_ts IS NULL")
    assert left[0][0] == 0
    mats = sql(url, "SELECT DISTINCT material_lot FROM product_lot WHERE order_id LIKE 'M%%'")
    assert ("PO-SS-0001",) in mats


def test_ship_when_good_reaches_order_qty_and_leftover_becomes_stock(env):
    url, repo, cmd, svc = env
    svc.add_order(T0, "고객사1", "A", 30, 3)                    # LOT 31개(여유 1개)
    svc.tick(T0)
    inspect_lot(url, f"{OID}-01-L1", 31, fail=0, minute=300)
    svc.tick(T0 + timedelta(hours=6))
    shipped = sql(url, f"SELECT shipped_ts FROM customer_order WHERE order_id = '{OID}-01'")[0][0]
    assert shipped == CFG.factory_time(300 + 29 * 0.01)        # 30번째 합격품 검사 시각
    assert erp.free_stock(repo.order_goods())["A"] == 1
    svc.add_order(T0 + timedelta(hours=7), "고객사2", "A", 30, 3)  # 여유 1개를 먼저 쓴다 -> 29 x 1.02 = 30개 생산
    o = sql(url, f"SELECT allocated FROM customer_order WHERE order_id = '{OID}-02'")[0][0]
    assert o == 1
    assert sql(url, f"SELECT sum(qty) FROM product_lot WHERE order_id = '{OID}-02'")[0][0] == 30


def test_shortfall_creates_makeup_lot(env):
    url, repo, cmd, svc = env
    svc.add_order(T0, "고객사1", "A", 30, 3)
    svc.tick(T0)
    inspect_lot(url, f"{OID}-01-L1", 31, fail=3, minute=300)   # 양품 28개 -> 2개 부족
    svc.tick(T0 + timedelta(hours=6))
    mk = sql(url, "SELECT lot_id, qty, kind FROM product_lot WHERE kind = 'makeup'")
    assert mk == [(f"{OID}-01-R1", 3, "makeup")]               # 2 x 1.02 올림 = 3
    svc.tick(T0 + timedelta(hours=6, minutes=1))
    assert sql(url, "SELECT count(*) FROM product_lot WHERE kind = 'makeup'")[0][0] == 1   # 두 번 만들지 않는다
    inspect_lot(url, f"{OID}-01-R1", 3, fail=0, minute=600)
    svc.tick(T0 + timedelta(hours=11))
    assert sql(url, f"SELECT shipped_ts FROM customer_order WHERE order_id = '{OID}-01'")[0][0] ==         CFG.factory_time(600 + 0.01)                              # 보충 LOT 2번째 합격품(28 + 2 = 30)


def test_broken_machine_is_skipped_for_new_lots(env):
    url, repo, cmd, svc = env
    # 08:00 전(그날 ERP 주문 전)에 M-01이 베어링 고장(평균 수리 6시간). 주문 하나만 넣는다
    event(url, -60, "M-01", "state", state="BREAKDOWN", cause="bearing")
    event(url, -60, "M-02", "state", state="IDLE")
    t = T0 - timedelta(minutes=59)
    svc.add_order(t, "고객사1", "B", 40, 3)
    svc.tick(t)
    mills = sql(url, "SELECT machine_id FROM work_order WHERE process = '밀링'")
    assert mills == [("M-02",)]


def test_dispatch_retries_after_failure(env):
    url, repo, _, svc = env
    cmd = FakeCommander(fail_after=5)
    svc.commander = cmd
    svc.tick(T0)
    total = sql(url, "SELECT count(*) FROM work_order")[0][0]
    assert len(cmd.sent) == 5 and total > 5
    cmd.fail_after = None
    svc.tick(T0 + timedelta(minutes=1))
    assert len(cmd.sent) == total                             # 남은 것만 다시 보냄, 중복 없음
    assert sql(url, "SELECT count(*) FROM work_order WHERE dispatched_ts IS NULL")[0][0] == 0


class AckCommander(FakeCommander):
    """시뮬레이터가 받았다는 확인을 주는 명령 담당(MQTT 흉내). lose에 든 작업지시는 첫 번째만 브로커에서 사라진다."""

    def __init__(self, lose=()):
        super().__init__()
        self.lose, self.acks = set(lose), set()

    def send_work_order(self, machine_id, payload):
        super().send_work_order(machine_id, payload)
        if payload["wo_id"] in self.lose:
            self.lose.discard(payload["wo_id"])      # 이번 것은 시뮬레이터에 닿지 않음(확인 없음)
        else:
            self.acks.add(payload["wo_id"])

    def take_received(self):
        got, self.acks = self.acks, set()
        return got


def _unreceived(url):
    return [r[0] for r in sql(url, "SELECT wo_id FROM work_order WHERE dispatched_ts IS NOT NULL AND received_ts IS NULL")]


def test_lost_work_order_is_sent_again_until_received(hold):
    """결정 0033: 브로커는 받았지만 시뮬레이터에 닿지 않은 작업지시를 확인이 없으면 다시 보낸다(2032년 멈춤 재발 방지)."""
    url, repo, _, _ = hold
    clock = [0.0]
    cmd = AckCommander()
    # ERP 주문은 끈다: 같은 시각 ERP 주문이 많으면 직접 넣은 주문의 첫 작업지시가 바로 나가지 않을 수 있다
    svc = MesService(config.parse({**CFG.raw, "orders": {**CFG.raw["orders"], "per_day": [0, 0]}}), repo, cmd)
    svc._mono = lambda: clock[0]
    svc.add_order(T0, "고객사1", "A", 30, 3)
    lost = {f"{OID}-01-L1-1"}                                # 첫 LOT의 선반 작업지시가 사라진다
    cmd.lose = set(lost)
    svc.tick(T0)
    assert lost <= {p["wo_id"] for _, p in cmd.sent}
    clock[0] = 1.0
    svc.tick(T0 + timedelta(minutes=1))                     # 확인을 DB에 적는다. 아직 5초 안이라 다시 보내지 않는다
    assert set(_unreceived(url)) - cmd.acks == lost          # 그 밖의 미확인은 방금 보내 확인이 아직 안 적힌 것뿐
    n = len(cmd.sent)
    clock[0] = 1.0 + CFG.raw["scheduling"]["dispatch_resend_s"]
    svc.tick(T0 + timedelta(minutes=2))                     # 확인이 없던 것만 다시 보낸다
    again = [p["wo_id"] for _, p in cmd.sent[n:] if p["wo_id"] in lost]
    assert sorted(again) == sorted(lost)
    svc.tick(T0 + timedelta(minutes=3))
    assert _unreceived(url) == []
    sent_ids = [p["wo_id"] for _, p in cmd.sent]
    assert all(sent_ids.count(w) == 1 for w in set(sent_ids) - lost)   # 받은 것은 다시 보내지 않는다


def test_direct_commander_counts_as_received(hold):
    """확인 기능이 없는 명령 담당(공장에 바로 넣는 과거 데이터·트윈)은 보내자마자 받은 것으로 적는다."""
    url, repo, cmd, svc = hold
    svc.add_order(T0, "고객사1", "A", 30, 3)
    svc.tick(T0)
    assert cmd.sent and _unreceived(url) == []


def test_forecast_shows_breakdown_as_delay_cause(env):
    url, repo, cmd, svc = env
    svc.add_order(T0, "고객사1", "A", 30, 3)
    svc.tick(T0)
    mill = sql(url, "SELECT machine_id FROM work_order WHERE process = '밀링'")[0][0]
    before = svc.order_forecasts(T0)[f"{OID}-01"].end
    event(url, 1, mill, "state", state="BREAKDOWN", cause="bearing")
    after = svc.order_forecasts(T0 + timedelta(minutes=1))[f"{OID}-01"]
    assert after.end > before
    assert after.wait.kind == "breakdown" and after.wait.where == mill


# ---- 5일차: 작업지시를 쥐고 계획 순서대로 하나씩 보낸다 ----
def _queued(url):
    """설비별 보냈지만 시작 안 한 작업지시 수."""
    return dict(sql(url, "SELECT machine_id, count(*) FROM work_order w WHERE dispatched_ts IS NOT NULL AND NOT EXISTS "
                         "(SELECT 1 FROM machine_event e WHERE e.wo_id = w.wo_id AND e.event_type = 'wo_start') GROUP BY 1"))


def test_hold_sends_one_per_machine_in_plan_order(hold):
    url, repo, cmd, svc = hold
    for i, p in enumerate("ABCAB"):
        svc.add_order(T0, f"고객사{i}", p, 40, 2 + i % 2)
    svc.tick(T0)
    assert all(n <= CFG.raw["scheduling"]["dispatch_ahead"] for n in _queued(url).values())
    held = sql(url, "SELECT count(*) FROM work_order WHERE dispatched_ts IS NULL")[0][0]
    assert held > 0                                                   # 나머지는 MES가 쥐고 있다
    runs = sql(url, "SELECT trigger, method, status, n_ops FROM schedule_run")
    assert len(runs) == 1 and runs[0][0] == "new_lot" and runs[0][1] == "cpsat" and runs[0][3] > 0
    # 보낸 작업지시는 그 설비의 계획에서 가장 앞이다
    for m, payload in cmd.sent:
        first = sql(url, "SELECT min(planned_start) FROM work_order WHERE machine_id = %s", (m,))[0][0]
        assert payload["planned_start"] == first.isoformat() or payload["seq"] > 1


def test_breakdown_triggers_reschedule_and_moves_held_work(hold):
    url, repo, cmd, svc = hold
    for i in range(4):
        svc.add_order(T0, f"고객사{i}", "A", 45, 3)
    svc.tick(T0)
    event(url, 1, "L-01", "state", state="BREAKDOWN", cause="random")
    svc.tick(T0 + timedelta(minutes=2))
    runs = sql(url, "SELECT trigger FROM schedule_run ORDER BY run_id")
    assert runs[-1][0] == "breakdown:L-01"
    svc.request_reschedule()
    svc.tick(T0 + timedelta(minutes=3))
    assert sql(url, "SELECT trigger FROM schedule_run ORDER BY run_id DESC LIMIT 1")[0][0] == "user"
