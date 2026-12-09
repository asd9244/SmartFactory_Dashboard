"""DB 백업·복원(7일차, 결정 0030). DB 이미지(timescale) 안에서 돈다: pg_dump·pg_restore·psql과 파이썬이 이미 있다.

백업 하나 = backups/backup-<현실 시각>/ 폴더 하나.
- state.tar.gz   시뮬레이터 이어 돌리기 기록(simstate 볼륨)
- db.dump        DB 전체(pg_dump 사용자 지정 형식, 압축됨)
- models.tar.gz  예지보전 모델(models 볼륨)
- meta.json      뜬 시각, 공장 시각, 크기, 걸린 초

순서: 이어 돌리기 기록을 먼저 복사하고 settle_s초 뒤 DB를 뜬다. 그래서 DB는 기록보다 조금 앞서 있고,
복원 뒤 시뮬레이터는 기록 시각부터 이어 돌며 그 사이를 다시 발행한다(보통 다시 켤 때와 같다).

명령:
  python3 backup.py loop             every_hours마다 하나(check_minutes마다 확인), keep개만 남김
  python3 backup.py now              지금 하나
  python3 backup.py restore [이름]   이름이 없으면 가장 최근 것. 복원 직전 지금 상태를 먼저 백업한다
복원은 DB를 쓰는 서비스를 모두 멈춘 뒤에 한다(restore.sh가 한다).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(os.environ.get("BACKUP_DIR", "/backups"))
STATE = Path(os.environ.get("SIM_STATE_DIR", "/state"))
MODELS = Path(os.environ.get("MODEL_DIR", "/models"))
DEFAULTS = {"every_hours": 24, "check_minutes": 10, "keep": 7, "settle_s": 3}
PREFIX = "backup-"


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} 백업: {msg}", flush=True)


def settings(path: str | None = None) -> dict:
    path = path or os.environ.get("FACTORY_CONFIG", "/config/factory.yaml")
    try:
        import yaml
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, ImportError):
        raw = {}
    return {**DEFAULTS, **(raw.get("backup") or {})}


# ---- 이름·보관 규칙(시험하는 부분) ----

def backup_name(now: datetime, tag: str = "") -> str:
    return f"{PREFIX}{now:%Y%m%d-%H%M%S}" + (f"-{tag}" if tag else "")


def name_time(name: str) -> datetime:
    return datetime.strptime(name[len(PREFIX):len(PREFIX) + 15], "%Y%m%d-%H%M%S")


def list_backups(root: Path) -> list[str]:
    """다 뜬 백업(meta.json이 있는 폴더)만, 오래된 것부터."""
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and p.name.startswith(PREFIX) and (p / "meta.json").exists())


def due(names: list[str], now: datetime, every_hours: float) -> bool:
    return not names or now - name_time(names[-1]) >= timedelta(hours=every_hours)


def to_prune(names: list[str], keep: int) -> list[str]:
    return names[:-keep] if keep > 0 and len(names) > keep else []


def pick(names: list[str], wanted: str | None) -> str:
    if not names:
        raise SystemExit("복원할 백업이 없습니다")
    if wanted is None:
        return names[-1]
    if wanted not in names:
        raise SystemExit(f"백업 {wanted}이 없습니다. 있는 것: {', '.join(names)}")
    return wanted


# ---- 실제로 뜨고 되돌리는 부분 ----

def _run(*args: str, stdin: str | None = None) -> str:
    r = subprocess.run(args, input=stdin, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{args[0]} 실패: {r.stderr.strip()[-2000:]}")
    return r.stdout


def _psql(sql: str, db: str | None = None, **var: str) -> str:
    args = ["psql", "-X", "-q", "-tA", "-v", "ON_ERROR_STOP=1"]
    if db:
        args += ["-d", db]
    for k, v in var.items():
        args += ["-v", f"{k}={v}"]
    return _run(*args, stdin=sql)   # 변수(:'x')는 표준 입력으로 준 SQL에서만 바뀐다


def _tar(src: Path, dst: Path) -> None:
    with tarfile.open(dst, "w:gz") as t:
        if src.exists():
            for p in sorted(src.iterdir()):
                t.add(p, arcname=p.name)


def _untar(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for p in dst.iterdir():   # 볼륨 자리 자체는 두고 안만 비운다
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    with tarfile.open(src, "r:gz") as t:
        t.extractall(dst, filter="data")


def take(cfg: dict, tag: str = "") -> str:
    started = time.monotonic()
    name = backup_name(datetime.now(), tag)
    tmp = ROOT / f".tmp-{name}"
    tmp.mkdir(parents=True)
    _tar(STATE, tmp / "state.tar.gz")
    time.sleep(float(cfg["settle_s"]))
    clock = _psql("SELECT factory_ts, speed FROM sim_clock WHERE id = 1").strip()   # DB를 뜨기 직전 공장 시각
    _run("pg_dump", "-Fc", "-Z", "6", "-f", str(tmp / "db.dump"))
    _tar(MODELS, tmp / "models.tar.gz")
    meta = {
        "real_ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "factory_ts": clock.split("|")[0] if clock else None,
        "speed": float(clock.split("|")[1]) if clock else None,
        "files": {p.name: p.stat().st_size for p in sorted(tmp.iterdir())},
        "seconds": round(time.monotonic() - started, 1),
    }
    (tmp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.rename(ROOT / name)   # 다 뜬 뒤에 이름을 붙인다: 중간에 꺼져도 반쪽 백업이 목록에 안 들어간다
    mb = sum(meta["files"].values()) / 1e6
    log(f"{name} 완료 ({mb:.1f}MB, {meta['seconds']}초, 공장 시각 {meta['factory_ts']})")
    for old in to_prune(list_backups(ROOT), int(cfg["keep"])):
        shutil.rmtree(ROOT / old)
        log(f"{old} 지움(최근 {cfg['keep']}개만 둔다)")
    return name


def restore(cfg: dict, wanted: str | None, safety: bool = True) -> str:
    target = pick(list_backups(ROOT), wanted)   # 복원 직전 백업보다 먼저 고른다
    src = ROOT / target
    if safety:
        log("복원 직전 상태를 먼저 백업합니다")
        take(cfg, "before-restore")
    db = os.environ.get("PGDATABASE", "factory")
    log(f"{target}으로 되돌립니다: DB {db}를 지우고 다시 만듭니다")
    _psql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
          "WHERE datname = :'target' AND pid <> pg_backend_pid();\n"
          'DROP DATABASE IF EXISTS :"target";\nCREATE DATABASE :"target";\n', db="postgres", target=db)
    # TimescaleDB 복원 순서: 확장 먼저 -> pre_restore -> pg_restore -> post_restore
    _psql("CREATE EXTENSION IF NOT EXISTS timescaledb;\nSELECT timescaledb_pre_restore();\n", db=db)
    listing = _run("pg_restore", "-l", str(src / "db.dump"))
    keep = "\n".join(line for line in listing.splitlines() if "EXTENSION - timescaledb" not in line)
    lst = ROOT / f".list-{target}"
    lst.write_text(keep, encoding="utf-8")
    try:
        _run("pg_restore", "--exit-on-error", "-L", str(lst), "-d", db, str(src / "db.dump"))
    finally:
        lst.unlink(missing_ok=True)
    _psql("SELECT timescaledb_post_restore();\nANALYZE;\n", db=db)
    _untar(src / "state.tar.gz", STATE)
    _untar(src / "models.tar.gz", MODELS)
    log(f"{target}으로 되돌렸습니다")
    return target


def report(message: str, detail: str) -> None:
    """실패를 오류 기록 표에 남긴다(이 서비스는 MQTT를 안 쓴다). DB가 죽었으면 컨테이너 로그에만 남는다."""
    sql = ("INSERT INTO error_log (factory_ts, real_ts, service, level, logger, message, detail) "
           "SELECT (SELECT factory_ts FROM sim_clock WHERE id = 1), now(), 'backup', 'ERROR', 'backup', "
           ":'msg', :'detail';\n")
    try:
        _psql(sql, msg=message, detail=detail[-4000:])
    except Exception as e:  # noqa: BLE001 - 남기지 못해도 백업 반복은 계속한다
        log(f"오류 기록 표에 쓰지 못함: {e}")


def loop(cfg: dict) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    for p in ROOT.glob(".tmp-*"):   # 뜨다가 꺼진 반쪽 백업
        shutil.rmtree(p, ignore_errors=True)
    log(f"{cfg['every_hours']}시간마다 백업, 최근 {cfg['keep']}개 보관 ({ROOT})")
    while True:
        try:
            if due(list_backups(ROOT), datetime.now(), float(cfg["every_hours"])):
                take(cfg)
        except Exception as e:  # noqa: BLE001 - 한 번 실패해도 다음 확인 때 다시 한다
            log(f"실패: {e}")
            report(f"백업 실패: {e}"[:1000], traceback.format_exc())
        time.sleep(float(cfg["check_minutes"]) * 60)


def main(argv: list[str]) -> None:
    cfg = settings()
    cmd = argv[1] if len(argv) > 1 else "loop"
    if cmd == "loop":
        # DB 이미지는 SIGINT로 멈춘다(docker compose stop). 반쯤 뜬 백업(.tmp-)은 다음에 켤 때 지운다
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            loop(cfg)
        except KeyboardInterrupt:
            log("멈춤")
    elif cmd == "now":
        ROOT.mkdir(parents=True, exist_ok=True)
        take(cfg)
    elif cmd == "restore":
        args = [a for a in argv[2:] if not a.startswith("--")]
        restore(cfg, args[0] if args else None, safety="--no-safety" not in argv)
    elif cmd == "list":
        for n in list_backups(ROOT):
            print(n, json.loads((ROOT / n / "meta.json").read_text(encoding="utf-8")).get("factory_ts"))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
