"""`mysql_collate_test`: сличения (collation) — разбор TSV, сверка словарей, поиск рисков в тексте.

Стратегия офлайн: база подменена — `mysql_collate_of` либо читает TSV из
подставленной команды, либо спрашивает `mysql_query_run`, который мы и
патчим. Остальное (diff, риски, формат) — чистые функции над текстом.
"""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_collate as mod
import mysql_.mysql_query


# ————— snapshot: откуда читать сличения —————


def test_of_from_source_tsv_skips_null_and_junk(monkeypatch):
    # `import subprocess` внутри функции — правим сам модуль subprocess.
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: SimpleNamespace(
        returncode=0, stderr='',
        stdout='title\tutf8mb4_bin\nghost\tNULL\nempty\t\nсломанная_строка\n'))

    assert mod.mysql_collate_of('t', source='docker exec db mysql -e ...') == \
        {'title': 'utf8mb4_bin'}


def test_of_source_failure_raises(monkeypatch):
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: SimpleNamespace(
        returncode=1, stderr='ssh: connect to host failed', stdout=''))

    with pytest.raises(RuntimeError, match='источник не ответил'):
        mod.mysql_collate_of('t', source='ssh db mysql -e ...')


def test_of_own_db_via_query(monkeypatch):
    seen = {}

    def fake_run(sql, params=(), **kw):
        seen['sql'], seen['params'] = sql, params
        return {'rows': [{'COLUMN_NAME': 'title', 'COLLATION_NAME': 'utf8mb4_bin'},
                         {'COLUMN_NAME': 'body', 'COLLATION_NAME': None}]}

    monkeypatch.setattr(mysql_.mysql_query, 'mysql_query_run', fake_run)
    got = mod.mysql_collate_of('article')

    assert got == {'title': 'utf8mb4_bin', 'body': None}
    assert seen['params'] == ('article',)
    assert 'COLLATION_NAME IS NOT NULL' in seen['sql']


def test_of_own_db_single_column(monkeypatch):
    seen = {}

    def fake_run(sql, params=(), **kw):
        seen['sql'], seen['params'] = sql, params
        return {'rows': []}

    monkeypatch.setattr(mysql_.mysql_query, 'mysql_query_run', fake_run)
    mod.mysql_collate_of('article', column='title')

    assert seen['params'] == ('article', 'title')


# ————— расхождение —————


def test_diff_sorted_with_placeholder():
    left = {'a': 'x', 'b': 'y', 'c': 'z'}
    right = {'a': 'x', 'b': 'w', 'd': 'q'}

    assert mod.mysql_collate_diff(left, right) == [('b', 'y', 'w'), ('c', 'z', '—'), ('d', '—', 'q')]


def test_diff_empty_when_same():
    assert mod.mysql_collate_diff({'a': 'x'}, {'a': 'x'}) == []


# ————— рискованные места в тексте —————


def test_risks_find_all_known_forms():
    sql = ("SELECT 1 FROM t WHERE a = CONCAT('x', @c);\n"
          "SELECT 1 FROM u WHERE b LIKE CONCAT('%', @c);\n"
          'CREATE TEMPORARY TABLE tmp AS SELECT 1;\n'
          'SELECT 1 UNION SELECT 2;\n')
    got = mod.mysql_collate_risks(sql)

    assert [one[0] for one in got] == [1, 2, 3, 4]
    assert 'CONCAT' in got[0][2] and 'UNION' in got[3][2]


def test_risks_ignore_commented_lines():
    # Тот же `UNION` в комментарии не опасен — и пугать им не должен.
    assert mod.mysql_collate_risks('-- CREATE TEMPORARY TABLE t\n'
                                  '# SELECT 1 UNION SELECT 2\n') == []


def test_risks_plain_code_is_clean():
    assert mod.mysql_collate_risks('SELECT id, name FROM t WHERE id = 5;') == []


def test_risks_text_capped_to_seventy():
    long_line = 'SELECT * FROM t WHERE name = CONCAT("' + 'a' * 200 + '", @c)'
    _, piece, _ = mod.mysql_collate_risks(long_line)[0]
    assert len(piece) <= 70


@pytest.mark.xfail(strict=True, reason='BUG: блочный комментарий /* … */ схлопывается '
                                       'в одну строку, и номера строк после него '
                                       'съезжаются относительно файла')
def test_risks_line_number_survives_block_comment():
    sql = ('/*\n заголовок\n в несколько строк\n*/\n'
           'SELECT 1 UNION SELECT 2;\n')

    # `UNION` стоит на 5-й строке файла — человек по этому номеру и пойдёт смотреть.
    assert mod.mysql_collate_risks(sql)[0][0] == 5


# ————— отчёт —————


def test_format_shows_diff_and_warning():
    said = mod.mysql_collate_format([('title', 'a_bin', 'a_general_ci')], [])

    assert 'разошлись' in said and 'title' in said
    assert 'опасных мест в тексте не видно' in said  # расхождение без рисков — проверка неполна


def test_format_says_same_when_no_diff_and_no_risks():
    assert 'сличения совпадают' in mod.mysql_collate_format([], [])


def test_format_lists_risks_even_without_diff():
    said = mod.mysql_collate_format([], [(7, 'SELECT 1 UNION SELECT 2', 'UNION таблиц')])

    assert 'падающие при разных сличениях' in said
    assert 'строка 7' in said
    assert '⚠ И расхождение' not in said


def test_format_warns_on_both_at_once():
    said = mod.mysql_collate_format([('a', 'x', 'y')], [(2, 'code', 'why')])
    assert 'И расхождение, и опасные места' in said


# ————— запуск как программы —————


def test_cli_help_exits_zero():
    root = str(Path(__file__).resolve().parents[1])
    got = subprocess.run([sys.executable, '-m', 'mysql_.mysql_collate', '--help'],
                         cwd=root, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0 and 'usage' in got.stdout.lower()
