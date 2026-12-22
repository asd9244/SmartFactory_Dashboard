"""화면을 볼 때만 공장 시간이 흐른다(결정 0034)."""
import threading

from backend.viewer import ViewerWatch, start_loop


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_pause_only_after_idle_and_while_running():
    now = Clock()
    w = ViewerWatch(idle_pause_s=300, resend_s=30, now=now)
    now.t = 299
    assert not w.due(10.0)          # 5분이 안 됨
    now.t = 300
    assert not w.due(0.0)           # 이미 멈춤: 보낼 것 없음
    assert w.due(10.0)              # 5분 동안 신호 없음 + 흐르는 중 → 멈춤
    now.t = 310
    assert not w.due(10.0)          # 방금 보냄: 30초 동안은 다시 보내지 않는다
    now.t = 330
    assert w.due(10.0)              # 그래도 흐르면(명령이 사라졌으면) 다시 보낸다


def test_heartbeat_resets_idle():
    now = Clock()
    w = ViewerWatch(idle_pause_s=300, now=now)
    now.t = 290
    w.seen()
    now.t = 500
    assert not w.due(10.0) and w.idle_s() == 210
    now.t = 590
    assert w.due(10.0)


def test_loop_sends_pause():
    now = Clock()
    w = ViewerWatch(idle_pause_s=300, now=now)
    now.t = 1000
    sent, stop = [], threading.Event()

    def pause():
        sent.append(True)
        stop.set()
    t = start_loop(w, lambda: ("ts", 10.0, "u"), pause, stop, interval_s=0.01)
    t.join(timeout=5)
    assert sent == [True]
