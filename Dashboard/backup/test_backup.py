"""백업 이름·보관 규칙. 실제로 뜨고 되돌리는 것은 backup/restore_test.sh(docker)로 시험한다."""
from datetime import datetime

import pytest

import backup as b


def test_name_round_trip_and_order():
    t = datetime(2026, 12, 9, 3, 0, 5)
    n = b.backup_name(t)
    assert n == "backup-20261209-030005"
    assert b.name_time(n) == t
    assert b.name_time(b.backup_name(t, "before-restore")) == t
    assert sorted([b.backup_name(datetime(2026, 12, 10)), n]) == [n, "backup-20261210-000000"]


def test_due_after_every_hours_or_when_empty():
    names = [b.backup_name(datetime(2026, 12, 9, 3, 0))]
    assert b.due([], datetime(2026, 12, 9), 24)
    assert not b.due(names, datetime(2026, 12, 10, 2, 59), 24)
    assert b.due(names, datetime(2026, 12, 10, 3, 0), 24)
    # PC가 꺼져 있다 며칠 뒤 켜지면 바로 하나
    assert b.due(names, datetime(2026, 12, 15, 9, 0), 24)


def test_prune_keeps_newest():
    names = [b.backup_name(datetime(2026, 12, d)) for d in range(1, 11)]
    assert b.to_prune(names, 7) == names[:3]
    assert b.to_prune(names[:5], 7) == []
    assert b.to_prune(names, 0) == []   # 0이면 지우지 않는다


def test_list_only_complete_and_pick(tmp_path):
    for n in ["backup-20261201-000000", "backup-20261202-000000"]:
        (tmp_path / n).mkdir()
        (tmp_path / n / "meta.json").write_text("{}")
    (tmp_path / "backup-20261203-000000").mkdir()            # 뜨다가 꺼짐(meta 없음)
    (tmp_path / ".tmp-backup-20261204-000000").mkdir()
    names = b.list_backups(tmp_path)
    assert names == ["backup-20261201-000000", "backup-20261202-000000"]
    assert b.pick(names, None) == "backup-20261202-000000"
    assert b.pick(names, "backup-20261201-000000") == "backup-20261201-000000"
    with pytest.raises(SystemExit):
        b.pick(names, "backup-20990101-000000")
    with pytest.raises(SystemExit):
        b.pick([], None)


def test_settings_reads_config_section(tmp_path):
    p = tmp_path / "f.yaml"
    p.write_text("backup:\n  keep: 3\n", encoding="utf-8")
    cfg = b.settings(str(p))
    assert cfg["keep"] == 3 and cfg["every_hours"] == 24
    assert b.settings(str(tmp_path / "none.yaml")) == b.DEFAULTS
