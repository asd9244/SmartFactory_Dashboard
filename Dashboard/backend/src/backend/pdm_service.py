"""실시간 예지보전 점수: DB에 새로 쌓인 센서 값과 이벤트를 읽어 학습 때와 같은 특징 코드(ml.features)로
가공 1시간마다 한 줄을 만들고, 모델로 점수를 매겨 pdm_score에 넣는다.

- 모델 파일은 history 단계가 만든다(MODEL_DIR/pdm.pkl). 없으면 이 기능은 꺼진다(화면에 "모델 없음").
- 다시 켜면 특징을 맞게 세려고 설비별 마지막 공구 교체·부품 교체 시각부터 다시 읽는다.
  이미 넣은 점수는 다시 넣지 않는다(같은 설비·시각이면 건너뜀).
- 수집기가 늦게 넣는 값을 놓치지 않으려고 공장 시각보다 MARGIN_MIN분 앞까지만 읽는다.
- 5일차: 경고(보전 권고)로 새로 올라가면 on_warning(설비, 원인)을 부른다. backend는 여기서 계획 보전 명령을 보낸다.
  다시 켤 때 예전 점수를 다시 계산해도 명령을 또 보내지 않도록, 켜기 전 마지막 점수 시각 뒤의 것만 본다.
"""
from __future__ import annotations

import copy
import heapq
import json
import logging
import pickle
import threading
from datetime import datetime, timedelta
from pathlib import Path

from ml.features import HourlyBuilder
from ml.model import MachineScorer

from .pdm_store import SCORE_COLUMNS, score_row

log = logging.getLogger(__name__)
MARGIN_MIN = 5
CHUNK = timedelta(days=1)


class PdmService:
    def __init__(self, cfg, repo, model_dir: str | Path) -> None:
        self.cfg, self.repo = cfg, repo
        self.model_dir = Path(model_dir)
        self.model = None
        self.meta: dict = {}
        self.last_ts: datetime | None = None
        self._pending: list = []
        self._lock = threading.Lock()
        self.on_warning = None
        self._level: dict[str, int] = {}
        self._act_after: datetime | None = None
        self.load()

    @property
    def enabled(self) -> bool:
        return self.model is not None

    def load(self) -> None:
        path = self.model_dir / "pdm.pkl"
        if not path.exists():
            log.info("예지보전 모델 파일 없음(%s): 점수 계산을 하지 않는다", path)
            return
        with open(path, "rb") as f:
            self.model = pickle.load(f)
        meta = self.model_dir / "pdm.json"
        self.meta = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        self.scorers = {m.id: MachineScorer(self.model, m.id) for m in self.cfg.machines}
        self.builder = HourlyBuilder.for_config(self.cfg, on_row=self._row)

    def export_state(self) -> tuple | None:
        """디지털 트윈용: 지금까지 센 특징·점수 상태의 복사본(builder, scorers). 모델은 복사하지 않고 같이 쓴다."""
        with self._lock:
            if not self.enabled or self.last_ts is None:
                return None
            b, cb = self.builder, self.builder.on_row
            b.on_row = None       # 실시간 서비스(DB 연결 포함)까지 복사하지 않게
            try:
                return copy.deepcopy((b, self.scorers), {id(self.model): self.model})
            finally:
                b.on_row = cb

    def _row(self, row) -> None:
        self.builder.rows.clear()   # 실시간은 줄을 모아 둘 필요가 없다
        self._pending.append(self.scorers[row.machine].push(row))

    def _start(self) -> datetime | None:
        faults = self.cfg.raw.get("faults") or {}
        tool_procs = set(self.cfg.raw.get("tool", {}).get("processes", []))
        part_procs = {p for k in ("bearing", "cooling") for p in faults.get(k, {}).get("processes", [])}
        proc = {m.id: m.process for m in self.cfg.machines}
        points = []
        for r in self.repo.pdm_start_points():
            p = proc.get(r["machine_id"])
            if p in tool_procs:
                points.append(r["tool"] or r["first"])
            if p in part_procs:
                points.append(r["replaced"] or r["first"])
        if not points:
            return None
        return min(points) - timedelta(minutes=1)

    def step(self, now: datetime) -> int:
        """공장 시각 now - MARGIN_MIN까지 새 값을 읽어 점수를 넣는다. 넣은 줄 수를 돌려준다."""
        if not self.enabled:
            return 0
        with self._lock:
            if self.last_ts is None:
                self.last_ts = self._start()
                if self.last_ts is None:
                    return 0
                self._act_after = self.repo.pdm_last_score_ts()
                log.info("예지보전 점수: %s부터 다시 읽는다", self.last_ts.isoformat())
            upto = now - timedelta(minutes=MARGIN_MIN)
            n = 0
            while self.last_ts < upto:
                t1 = min(upto, self.last_ts + CHUNK)
                readings, events = self.repo.pdm_feed(self.last_ts, t1)
                m = self.cfg.minutes_of
                items = heapq.merge(((ts, 0, mid, a, b) for ts, mid, a, b in readings),
                                    ((ts, 1, mid, a, b) for ts, mid, a, b in events), key=lambda x: x[0])
                for ts, kind, mid, a, b in items:
                    if kind == 0:
                        self.builder.add_reading(m(ts), mid, a, b)
                    else:
                        self.builder.add_event(m(ts), mid, a, b)
                self.builder.flush()       # t1까지는 다 읽었으므로 마지막 시각도 처리해도 된다
                rows = [score_row(self.cfg, self.model, sc) for sc in self._pending]
                self._warn(self._pending)
                self._pending = []
                self.repo.insert_scores(rows, SCORE_COLUMNS)
                n += len(rows)
                self.last_ts = t1
            return n


    def _warn(self, scores) -> None:
        for sc in scores:
            prev = self._level.get(sc.machine, 0)
            self._level[sc.machine] = sc.level
            if sc.level == 2 and prev < 2 and sc.cause and self.on_warning:
                ts = self.cfg.factory_time(sc.t_end)
                if self._act_after is None or ts > self._act_after:
                    log.info("예지보전 경고: %s %s -> 계획 보전 명령", sc.machine, sc.cause)
                    try:
                        self.on_warning(sc.machine, sc.cause)
                    except Exception:   # noqa: BLE001 - 명령 실패는 다음 경고 때 다시
                        log.exception("계획 보전 명령 실패")


def start_loop(service: PdmService, clock, stop: threading.Event, interval_s: float = 2.0) -> threading.Thread:
    def loop():
        while not stop.is_set():
            try:
                row = clock()
                if row is not None:
                    service.step(row[0])
            except Exception:   # noqa: BLE001 - 한 번 실패해도 다음 주기에 다시 한다
                log.exception("예지보전 점수 계산 실패")
            stop.wait(interval_s)
    t = threading.Thread(target=loop, name="pdm-loop", daemon=True)
    t.start()
    return t
