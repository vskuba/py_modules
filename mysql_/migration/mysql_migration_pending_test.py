"""`mysql_migration_pending`: что поедет на базу — каталог во временном пути, база подставлена.

`mysql_source_ask` подменяется: ни subprocess, ни ssh, ни живой mysql. Опасные места,
разметка «поедет/не поедет» и отчёт — своя логика модуля, её и проверяем.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла; разворачиваем пути так же,
# как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

import mysql_.migration.mysql_migration_pending as mod
from mysql_.migration.mysql_migration_pending import (
    mysql_migration_pending, mysql_migration_pending_applied,
    mysql_migration_pending_format, _danger_of, main)


# ————— опасные места —————


@pytest.mark.parametrize('text,expected', [
    ('SELECT 1;', []),
    ('DELETE FROM `orders`;', ['DELETE FROM orders']),
    # WHERE.DELETE не отменяет: называть — долг модуля, решать — человеку
    ('DELETE FROM `orders` WHERE id = 1;', ['DELETE FROM orders']),
    ('TRUNCATE TABLE logs;', ['TRUNCATE logs — таблица чистится целиком']),
    ('truncate table logs;', ['TRUNCATE logs — таблица чистится целиком']),
    ('DROP TABLE IF EXISTS tmp;', ['DROP TABLE tmp']),
    ('DROP DATABASE legacy;', ['DROP DATABASE — база сносится']),
    ('UPDATE t SET a = 1;', ['UPDATE t SET без WHERE — переписывает все строки']),
    ('UPDATE t SET a = 1 WHERE id = 2;', []),
    ('ALTER TABLE t DROP COLUMN old;', ['DROP COLUMN old']),
    ('SET FOREIGN_KEY_CHECKS = 0;',
     ['FOREIGN_KEY_CHECKS = 0 — правила связей не сработают']),
])
def test_danger_named_by_code(text, expected):
    """Каждая примета называется один раз словами; UPDATE с WHERE чист."""
    assert _danger_of(text) == expected


def test_danger_ignores_comments():
    """Опасное слово в шапке-пояснении — шум, а не находка: ищется по коду."""
    assert _danger_of('-- тут был TRUNCATE TABLE x;\n/* DROP TABLE q; */\nSELECT 1;') == []


def test_danger_lookahead_stops_at_semicolon():
    """WHERE относится только к своему запросу: второй без WHERE виден отдельно."""
    got = _danger_of('UPDATE a SET x = 1 WHERE id < 0; UPDATE b SET y = 2;')
    assert got == ['UPDATE b SET без WHERE — переписывает все строки']


def test_danger_deduped():
    """Одинаковые находки одного файла не дублируются."""
    assert _danger_of('DELETE FROM a;\nDELETE FROM a;') == ['DELETE FROM a']


# ————— что поедет —————


def _catalog(tmp_path):
    """Корень с двумя миграциями и подкаталог local/ с разовой загрузкой."""
    (tmp_path / '20240101_a.sql').write_text('SELECT 1;\n', encoding='utf-8')
    (tmp_path / '20240102_b.sql').write_text('DELETE FROM t;\n', encoding='utf-8')
    (tmp_path / 'local').mkdir()
    (tmp_path / 'local' / '20240103_seed.sql').write_text('INSERT INTO t VALUES (1);\n',
                                                          encoding='utf-8')
    return tmp_path


def test_applied_and_subdir_do_not_run(tmp_path):
    """Применённое и подкаталог — runs=False с внятным why; остальное поедет."""
    rows = mysql_migration_pending(_catalog(tmp_path), applied=['20240101_a'])
    by_file = {r['file']: r for r in rows}
    assert by_file['20240101_a.sql']['runs'] is False
    assert by_file['20240101_a.sql']['why'] == 'уже применена'
    assert by_file['20240102_b.sql']['runs'] is True
    assert by_file['20240102_b.sql']['danger'] == ['DELETE FROM t']
    deep = by_file[str(Path('local') / '20240103_seed.sql')]
    assert deep['runs'] is False and 'подкаталог local/' in deep['why']


def test_without_source_root_files_all_run(tmp_path):
    """Без сверки с базой «поедет» значит «лежит в корне»: применённые тоже True."""
    rows = mysql_migration_pending(_catalog(tmp_path))
    runs = {r['file'] for r in rows if r['runs']}
    assert runs == {'20240101_a.sql', '20240102_b.sql'}


def test_applied_read_from_source_query(monkeypatch):
    """С состоянием базы спрашиваются её же запросом; вывод чистится от пустых строк."""
    calls = []

    def fake_ask(source, sql='', **kw):
        calls.append((source, sql))
        return {'ok': True, 'out': 'a\nb \n\n', 'said': ''}

    monkeypatch.setattr(mod, 'mysql_source_ask', fake_ask)
    assert mysql_migration_pending_applied('ssh db mysql') == ['a', 'b']
    assert calls == [('ssh db mysql', 'SELECT migration_id FROM _yoyo_migration')]


def test_applied_empty_when_database_silent(monkeypatch):
    """База не ответила — пустой список без исключения: «применённых не видно»."""
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda source, sql='', **kw: {'ok': False, 'out': '', 'said': 'нет'})
    assert mysql_migration_pending_applied('ssh db mysql') == []


# ————— отчёт словами —————


def test_report_counts_and_warns(tmp_path):
    """Счётчик «поедет/всего», опасные места под каждой миграцией, итог по опасностям."""
    rep = mysql_migration_pending_format(mysql_migration_pending(_catalog(tmp_path),
                                                                 applied=['20240101_a']))
    assert 'Поедет миграций: 1 из 3.' in rep
    assert '→ 20240102_b.sql' in rep and '⚠ DELETE FROM t' in rep
    assert 'Не поедет — подкаталоги (1)' in rep
    assert 'Уже применено: 1.' in rep
    assert 'Опасных мест в уезжающем: 1' in rep


def test_report_without_check_says_so(tmp_path):
    """Без сверки с базой отчёт обязан сказать, что «поедет» — не «не применена»."""
    rep = mysql_migration_pending_format(mysql_migration_pending(_catalog(tmp_path)),
                                         checked=False)
    assert 'Сверки с базой не было' in rep


def test_report_empty_catalog():
    """Пустой каталог — нулевой счётчик, а не молчание и не падение."""
    assert mysql_migration_pending_format([]).startswith('Поедет миграций: 0 из 0.')


# ————— код возврата CLI —————


def test_main_exit_codes(tmp_path, monkeypatch, capsys):
    """1 — в уезжающем опасное место; 0 — чисто: решение, а не печать."""
    monkeypatch.setattr(sys, 'argv', ['prog', str(_catalog(tmp_path))])
    assert main() == 1

    quiet = tmp_path / 'quiet'
    quiet.mkdir()
    (quiet / '20240101_a.sql').write_text('SELECT 1;\n', encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['prog', str(quiet)])
    capsys.readouterr()
    assert main() == 0
