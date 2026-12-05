"""Тесты `cronicle_log`: уборка по сроку, страховки, размеры, отчёт — офлайн, всё в tmp_path.

Файлы заводятся в временном каталоге, mtime ставится вручную; живой каталог
Cronicle, сеть и журнал (подменой) не трогаются.
"""
import os
import types

import cronicle_.cronicle_log as log_mod
from cronicle_.cronicle_log import (
    _dir_size,
    _file_size,
    _inside,
    _size_text,
    cronicle_log_prune,
    cronicle_log_report,
    cronicle_log_sizes,
)

DAY = 86400


def _touch(path: str, age_days: float, size: int = 10) -> str:
    """Файл с содержимым и возрастом в сутках: возраст — mtime, как у ротации Cronicle."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(b'x' * size)
    stamp = (log_mod.time.time() - age_days * DAY)
    os.utime(path, (stamp, stamp))
    return path


def _silence(monkeypatch):
    monkeypatch.setattr(log_mod, 'logger_info', lambda *a, **k: None)


# ————— уборка по сроку —————

def test_prune_removes_old_keeps_recent_and_empty_dirs(tmp_path, monkeypatch):
    """Старше срока — файл и опустевшая дата выметены; свежее и корень — на месте."""
    _silence(monkeypatch)
    base = str(tmp_path)
    old = _touch(os.path.join(base, 'logs', 'archives', '2026', '01', '05', 'a.log.gz'), age_days=5)
    fresh = _touch(os.path.join(base, 'logs', 'archives', '2026', '06', '15', 'b.log.gz'), age_days=0.5)

    stats = cronicle_log_prune(keep_days=3, base_dir=base)

    assert not os.path.exists(old), 'файл старше срока обязан исчезнуть'
    assert os.path.exists(fresh), 'свежий лог трогать нельзя'
    root = os.path.join(base, 'logs', 'archives')
    assert os.path.isdir(root), 'корень archives остаётся: Cronicle пишет в него'
    assert not os.path.isdir(os.path.join(root, '2026', '01')), 'опустевшая дата убирается'
    assert stats['files'] == 1 and stats['bytes'] > 0
    assert stats['kept_days'] == 3
    # Опустели 05-е и месяц 01 — два каталога; 2026-й стоит до сих пор в нём 06-й.
    assert stats['dirs'] == 2


def test_prune_zero_days_clamped_to_one(tmp_path, monkeypatch):
    """Ноль превращается в сутки: «снести и сегодняшний лог» уборка не делает."""
    _silence(monkeypatch)
    base = str(tmp_path)
    two_days = _touch(os.path.join(base, 'logs', 'archives', 'x.log'), age_days=2)
    today = _touch(os.path.join(base, 'logs', 'archives', 'today.log'), age_days=0.2)

    stats = cronicle_log_prune(keep_days=0, base_dir=base)

    assert stats['kept_days'] == 1
    assert not os.path.exists(two_days) and os.path.exists(today)


def test_prune_second_target_dir_also_cleaned(tmp_path, monkeypatch):
    """`logs/jobs` — вторая цель уборки: и там старое сносится."""
    _silence(monkeypatch)
    base = str(tmp_path)
    old = _touch(os.path.join(base, 'logs', 'jobs', 'run-1.log'), age_days=10)

    stats = cronicle_log_prune(keep_days=3, base_dir=base)

    assert not os.path.exists(old) and stats['files'] == 1


def test_prune_missing_dirs_is_quiet_zero(tmp_path, monkeypatch):
    """Свежая установка без ротации — нули, а не ошибка."""
    _silence(monkeypatch)
    stats = cronicle_log_prune(keep_days=3, base_dir=str(tmp_path / 'nowhere'))
    assert stats == {'files': 0, 'bytes': 0, 'dirs': 0, 'kept_days': 3}


def test_prune_never_follows_symlink_out(tmp_path, monkeypatch):
    """Симлинк из архивов наружу: уборка не разыменовывает его — цель живёт дальше."""
    _silence(monkeypatch)
    base = str(tmp_path / 'cronicle')
    outside = str(tmp_path / 'outside.log')
    _touch(outside, age_days=9)
    link = os.path.join(base, 'logs', 'archives', 'escape.log')
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.symlink(outside, link)
    stamp = log_mod.time.time() - 9 * DAY
    os.utime(link, (stamp, stamp), follow_symlinks=False)

    cronicle_log_prune(keep_days=3, base_dir=base)

    assert os.path.exists(outside), 'чужой файл по симлинку удалён быть не может'


def test_prune_skips_archives_symlinked_outside(tmp_path, monkeypatch):
    """Целый `archives` — симлинк наружу: страховка `_inside` обязана промолчать и не чистить."""
    _silence(monkeypatch)
    base = str(tmp_path / 'cronicle')
    elsewhere = tmp_path / 'elsewhere' / 'deep'
    victim = _touch(str(elsewhere / 'old.log'), age_days=9)
    os.makedirs(os.path.join(base, 'logs'), exist_ok=True)
    os.symlink(str(elsewhere), os.path.join(base, 'logs', 'archives'))

    stats = cronicle_log_prune(keep_days=3, base_dir=base)

    assert os.path.exists(victim), 'уборка ушла бы в чужой каталог по симлинку'
    assert stats['files'] == 0


# ————— страховка `_inside` —————

def test_inside_paths(tmp_path):
    """Внутри — только лежащее под каталогом; сам каталог себе не «внутри»."""
    base = str(tmp_path)
    assert _inside(os.path.join(base, 'logs', 'a'), base)
    assert not _inside(base, base)
    assert not _inside(str(tmp_path.parent), base)


def test_inside_rejects_relative_mix_and_bogus():
    """Смесь относительного с абсолютным и пустяковые пути — «не внутри», без падения."""
    assert not _inside('logs/archives', '/nonexistent-base-xyz')
    assert not _inside('', '')


# ————— размеры —————

def test_sizes_reports_both_heaps(tmp_path, monkeypatch):
    """Архивы и история прогонов считаются раздельно; каталога нет — ноль."""
    import stat
    monkeypatch.setattr(log_mod, '_file_size',
                        lambda info: info.st_size if stat.S_ISREG(info.st_mode) else 0)
    base = str(tmp_path)
    _touch(os.path.join(base, 'logs', 'archives', 'a.gz'), age_days=1, size=1000)
    _touch(os.path.join(base, 'data', 'jobs', 'day', 'j.json'), age_days=1, size=2000)

    assert cronicle_log_sizes(base_dir=base) == {'archives': 1000, 'jobs': 2000}
    assert cronicle_log_sizes(base_dir=str(tmp_path / 'nope')) == {'archives': 0, 'jobs': 0}


def test_dir_size_counts_directories_too(tmp_path, monkeypatch):
    """Каталоги тоже в счёте (как `du`): сотни тысяч хеш-каталогов — это гигабайты."""
    monkeypatch.setattr(log_mod, '_file_size', lambda info: 512)
    root = tmp_path / 'jobs'
    _touch(str(root / 'a' / 'b' / 'f.json'), age_days=0)

    # root + a + b + f.json = 4 записи по 512.
    assert _dir_size(str(root)) == 4 * 512


def test_file_size_blocks_not_length():
    """Мерим блоки (как `du`), а не длину: 110 тысяч файлов по байту — гигабайт на диске."""
    assert _file_size(types.SimpleNamespace(st_blocks=8, st_size=1)) == 8 * 512
    assert _file_size(types.SimpleNamespace(st_blocks=None, st_size=7)) == 7


# ————— отчёт —————

def test_size_text_steps_by_thresholds():
    """КБ до мегабайта, МБ до гигабайта, дальше ГБ: порядок читается с одного взгляда."""
    assert _size_text(0) == '0 КБ'
    assert _size_text(3 * 1024) == '3 КБ'
    assert _size_text(2 * 1024 * 1024 + 512 * 1024) == '2.5 МБ'
    assert _size_text(3 * 1024 ** 3) == '3.00 ГБ'


def test_report_line_holds_both_halves():
    """Строка отчёта: сколько убрали и сколько осталось — обе кучи названы."""
    line = cronicle_log_report(
        {'files': 12, 'bytes': 4096, 'dirs': 3, 'kept_days': 3},
        {'archives': 2 * 1024 * 1024, 'jobs': 512 * 1024})

    assert 'держим 3 сут.' in line
    assert 'убрано 12 файлов' in line and '4 КБ' in line
    assert 'архивы 2.0 МБ' in line and 'история прогонов 512 КБ' in line


def test_report_survives_missing_keys():
    """Пустые словари — прежние нули и значение по умолчанию, а не `KeyError`."""
    line = cronicle_log_report({}, {})
    assert 'убрано 0 файлов' in line and 'архивы 0 КБ' in line
