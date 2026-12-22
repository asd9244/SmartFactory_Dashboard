"""이어 돌리기용 기록(저널). 시뮬레이터를 다시 켜면 이 기록대로 빠르게 다시 돌려 꺼지기 전 상태로 돌아간다.

같은 시드·같은 입력이면 같은 결과가 나오므로(재현성), 공장 상태 전체를 저장하지 않고
입력(작업지시를 언제 넣었는지)과 마지막 공장 시각만 적어 둔다.

파일 (state_dir 안):
- run.json      실행 ID, 시드, 설정 지문. 처음 켤 때 한 번 쓴다
- journal.jsonl 한 줄에 하나. recv(작업지시·고장 명령 받음), sub(공장에 넣음, 공장 시각 t), speed(배속 바뀜), pause(멈춤·다시 흐름)
- clock.json    마지막으로 발행을 마친 공장 시각. 1분마다 덮어쓴다
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .core import FaultCommand, WorkOrder

Command = WorkOrder | FaultCommand


def _key(item: Command) -> str:
    return item.cmd_id if isinstance(item, FaultCommand) else item.wo_id


NOT_SIMULATOR = ("twin", "opcua", "screen", "warehouse", "errlog", "backup", "viewer")   # 공장 결과에 영향이 없는 설정 절(트윈, 수집 경로, 화면 표시, 창고 그림, 오류 기록, 백업, 볼 때만 돌기). 바꿔도 이어 돌린 결과가 같으므로 지문에서 뺀다


def config_fingerprint(raw: dict) -> str:
    raw = {k: v for k, v in raw.items() if k not in NOT_SIMULATOR}
    return hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()[:16]


@dataclass
class Restored:
    """다시 켤 때 읽어 낸 내용."""
    run_id: str
    fingerprint: str
    resume_t: float = 0.0                                              # 여기까지는 이미 발행했다
    submits: list[tuple[float, Command]] = field(default_factory=list)  # 넣은 순서대로
    pending: list[Command] = field(default_factory=list)              # 받았지만 공장에 넣기 전에 꺼진 것
    speed: float | None = None
    paused: bool = False                                               # 꺼질 때 멈춰 있었는지

    @property
    def is_new(self) -> bool:
        return self.resume_t == 0 and not self.submits and not self.pending


class Journal:
    def __init__(self, state_dir: str | Path, fingerprint: str) -> None:
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # MQTT 수신 스레드와 구동 스레드가 함께 쓴다
        self.restored = self._read(fingerprint)
        self._f = open(self.dir / "journal.jsonl", "a", encoding="utf-8")

    def _read(self, fingerprint: str) -> Restored:
        run_path = self.dir / "run.json"
        if not run_path.exists():
            run = {"run_id": uuid.uuid4().hex[:8], "fingerprint": fingerprint}
            _atomic_write(run_path, run)
            return Restored(run["run_id"], fingerprint)
        run = json.loads(run_path.read_text(encoding="utf-8"))
        r = Restored(run["run_id"], run["fingerprint"])
        clock = self.dir / "clock.json"
        if clock.exists():
            r.resume_t = float(json.loads(clock.read_text(encoding="utf-8"))["t"])
        received: dict[str, Command] = {}
        submitted: set[str] = set()
        path = self.dir / "journal.jsonl"
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue  # 꺼지는 순간 반쯤 쓴 마지막 줄
                if d["k"] == "recv":
                    item = FaultCommand(**d["fault"]) if "fault" in d else WorkOrder(**d["wo"])
                    received.setdefault(_key(item), item)
                elif d["k"] == "sub" and d["id"] in received and d["id"] not in submitted:
                    submitted.add(d["id"])
                    r.submits.append((float(d["t"]), received[d["id"]]))
                elif d["k"] == "speed":
                    r.speed = float(d["s"])
                elif d["k"] == "pause":
                    r.paused = bool(d["p"])
        r.pending = [item for key, item in received.items() if key not in submitted]
        return r

    def _append(self, d: dict) -> None:
        with self._lock:
            self._f.write(json.dumps(d, ensure_ascii=False) + "\n")
            self._f.flush()

    def received(self, item: Command) -> None:
        """MQTT로 받자마자 적는다. 적고 나서 수신 확인이 나가므로, 꺼져도 잃지 않는다."""
        kind = "fault" if isinstance(item, FaultCommand) else "wo"
        self._append({"k": "recv", kind: asdict(item)})

    def submitted(self, t: float, item: Command) -> None:
        self._append({"k": "sub", "t": t, "id": _key(item)})

    def speed(self, s: float) -> None:
        self._append({"k": "speed", "s": s})

    def pause(self, p: bool) -> None:
        self._append({"k": "pause", "p": p})

    def clock(self, t: float) -> None:
        _atomic_write(self.dir / "clock.json", {"t": t})

    def close(self) -> None:
        self._f.close()


def _atomic_write(path: Path, d: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, path)


def replay(factory, restored: Restored) -> int:
    """기록대로 작업지시·고장 명령을 같은 공장 시각에 다시 넣으며 resume_t까지 빠르게 돌린다. 넣은 수를 돌려준다.
    발행을 막는 것은 부르는 쪽 몫이다(MqttSink.mute_before)."""
    from .runner import apply
    for t, item in restored.submits:
        factory.run_until(t)
        apply(factory, item)
    factory.run_until(restored.resume_t)
    return len(restored.submits)
