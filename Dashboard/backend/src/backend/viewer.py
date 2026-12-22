"""화면을 보고 있을 때만 공장 시간이 흐르게 한다(결정 0034).

화면은 탭이 보이는 동안 heartbeat_s(현실 초)마다 "보고 있음" 신호를 보낸다.
신호가 idle_pause_s(현실 초) 동안 없는데 공장 시간이 흐르고 있으면 멈춤 명령을 보낸다.
다시 흐르게 하는 것은 사람이 "다시 시작"을 눌러서만 한다.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger("backend.viewer")


class ViewerWatch:
    def __init__(self, idle_pause_s: float, resend_s: float = 30.0, now: Callable[[], float] = time.monotonic):
        self.idle_pause_s = idle_pause_s
        self.resend_s = resend_s          # 멈춤 명령이 사라졌을 때를 대비해, 계속 흐르면 이 간격으로 다시 보낸다
        self._now = now
        self._last_seen = now()           # 백엔드가 켜진 때부터 센다
        self._last_sent: float | None = None
        self._lock = threading.Lock()

    def seen(self) -> None:
        with self._lock:
            self._last_seen = self._now()
            self._last_sent = None

    def idle_s(self) -> float:
        with self._lock:
            return self._now() - self._last_seen

    def due(self, speed: float) -> bool:
        """지금 멈춤 명령을 보내야 하나. speed > 0 = 공장 시간이 흐르는 중."""
        with self._lock:
            now = self._now()
            if speed <= 0 or now - self._last_seen < self.idle_pause_s:
                return False
            if self._last_sent is not None and now - self._last_sent < self.resend_s:
                return False
            self._last_sent = now
            return True


def start_loop(watch: ViewerWatch, clock, pause: Callable[[], None], stop: threading.Event,
               interval_s: float = 5.0) -> threading.Thread:
    """interval_s(현실 초)마다 공장 시각의 배속을 보고, 아무도 안 보는데 흐르고 있으면 멈춘다."""
    def loop():
        while not stop.is_set():
            try:
                row = clock()
                if row is not None and watch.due(float(row[1])):
                    pause()
                    log.warning("화면을 %d분 넘게 아무도 보지 않아 공장 시간을 멈춤", round(watch.idle_pause_s / 60))
            except Exception:   # noqa: BLE001 - 한 번 실패해도 다음 주기에 다시 한다
                log.exception("자동 멈춤 확인 실패")
            stop.wait(interval_s)
    t = threading.Thread(target=loop, name="viewer-loop", daemon=True)
    t.start()
    return t
