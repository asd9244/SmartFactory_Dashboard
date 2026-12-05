from datetime import timedelta

from backend.service import MesService
from simulator import config

CFG = config.load()
T0 = CFG.start_time


class FakeRepo:
    def __init__(self):
        self.orders, self.lots, self.wos, self.dispatched = {}, [], [], {}

    def order_exists(self, order_id):
        return order_id in self.orders

    def machine_loads(self):
        out = {}
        for w in self.wos:
            if w.machine_id not in out or w.planned_end > out[w.machine_id][0]:
                out[w.machine_id] = (w.planned_end, w.product)
        return out

    def insert_plan(self, orders, lots, wos):
        self.orders.update({o.order_id: o for o in orders})
        self.lots += lots
        self.wos += wos

    def undispatched(self, limit=500):
        lot_mat = {lt.lot_id: lt.material_lot for lt in self.lots}
        return [(w, lot_mat[w.lot_id]) for w in self.wos if w.wo_id not in self.dispatched][:limit]

    def mark_dispatched(self, wo_id, ts):
        self.dispatched[wo_id] = ts


class FakeCommander:
    def __init__(self, fail_after=None):
        self.sent, self.fail_after = [], fail_after

    def send_work_order(self, machine_id, payload):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise ConnectionError("브로커 끊김")
        self.sent.append((machine_id, payload))


def test_orders_released_once_per_day_at_0800():
    repo, cmd = FakeRepo(), FakeCommander()
    svc = MesService(CFG, repo, cmd)
    svc.tick(T0 - timedelta(minutes=1))
    assert repo.orders == {}
    svc.tick(T0)
    svc.tick(T0 + timedelta(minutes=5))          # 같은 날 다시 불러도 또 내지 않는다
    assert sorted(repo.orders) == ["T20261201-01", "T20261201-02", "T20261201-03"]
    assert len(repo.lots) == 4 and len(repo.wos) == 16      # A 60 -> 30+30, B 50, C 40 / LOT마다 공정 4개
    svc.tick(T0 + timedelta(days=1))
    assert len(repo.orders) == 6


def test_catch_up_missed_days():
    repo = FakeRepo()
    MesService(CFG, repo, FakeCommander()).tick(T0 + timedelta(days=2, hours=1))
    assert len(repo.orders) == 9                             # 꺼져 있던 동안의 날도 낸다


def test_dispatch_sends_each_work_order_to_its_machine():
    repo, cmd = FakeRepo(), FakeCommander()
    MesService(CFG, repo, cmd).tick(T0)
    assert len(cmd.sent) == 16 and len(repo.dispatched) == 16
    for machine, payload in cmd.sent:
        assert payload["machine"] == machine
        assert payload["material_lot"].startswith("RB-")


def test_dispatch_retries_after_failure():
    repo, cmd = FakeRepo(), FakeCommander(fail_after=5)
    svc = MesService(CFG, repo, cmd)
    svc.tick(T0)
    assert len(repo.dispatched) == 5                         # 6번째에서 끊김 -> 멈춤
    cmd.fail_after = None
    svc.tick(T0 + timedelta(minutes=1))
    assert len(repo.dispatched) == 16 and len(cmd.sent) == 16   # 남은 것만 다시 보냄, 중복 없음


def test_later_day_plan_starts_after_earlier_work():
    repo = FakeRepo()
    svc = MesService(CFG, repo, FakeCommander())
    svc.tick(T0)
    first_g01_end = max(w.planned_end for w in repo.wos if w.machine_id == "G-01")
    svc.tick(T0 + timedelta(days=1))
    day2 = [w for w in repo.wos if w.wo_id.startswith("T20261202") and w.machine_id == "G-01"]
    assert min(w.planned_start for w in day2) >= min(first_g01_end, T0 + timedelta(days=1))
