"""Тесты `sql_build`: сборка SQL-значений, UPDATE и INSERT — офлайн, без базы.

Проверяется договор переноса данных: `None` — это `NULL`, а не пустая строка;
длинное и «колючее» уходит base64, который обязан декодироваться обратно;
имена таблиц и столбцов проверяются на входе; в `UPDATE` — по одному
присваиванию на команду, `COLLATE` — только там, где сравнение.
"""
import base64
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from sql_.sql_build import sql_build_insert, sql_build_update, sql_build_value

REPO = Path(__file__).resolve().parents[1]


# ————— значение —————

def test_none_is_null_not_empty_string():
    """`NULL` ≠ `''`: у пустой строки и отсутствия значения разные смыслы."""
    assert sql_build_value(None) == 'NULL'
    assert sql_build_value('') == "''"


def test_bool_maps_to_one_and_zero_before_int():
    """`True/False` — `1/0`, а не `True`/`False`: bool — подкласс int, очередь важна."""
    assert sql_build_value(True) == '1'
    assert sql_build_value(False) == '0'


def test_numbers_pass_through_as_is():
    assert sql_build_value(42) == '42'
    assert sql_build_value(-1.5) == '-1.5'


def test_short_plain_string_is_plain_literal():
    """Короткая чистая строка читается глазами: литерал, никакого base64."""
    assert sql_build_value('привет') == "'привет'"
    assert sql_build_value("a" * 60) == "'" + 'a' * 60 + "'"


def test_boundary_sixtyone_chars_goes_to_base64():
    """Граница 60: на 61-м знаке — `FROM_BASE64`, читаемость файла не тонет в base64."""
    assert sql_build_value('a' * 61).startswith('CONVERT(FROM_BASE64(')
    assert 'USING utf8mb4)' in sql_build_value('a' * 61)


@pytest.mark.parametrize('tricky', ["it's", 'a\\b', 'line\nbreak', 'tab\there',
                                    'say "hi"', 'nul\x00here'])
def test_tricky_chars_prefer_base64_over_escaping(tricky):
    """Кавычки, слеши и переводы — base64: экранирование надо делать безошибочно каждый раз."""
    assert sql_build_value(tricky).startswith('CONVERT(FROM_BASE64(')


def test_base64_decodes_back_to_the_original():
    """то, что положено в `FROM_BASE64`, обязано декодироваться в исходный текст."""
    for original in ('x' * 200, 'привет мир ' * 20, 'em-dash — \U0001F600' * 10):
        sql = sql_build_value(original)
        packed = re.search(r"FROM_BASE64\('([^']+)'\)", sql).group(1)
        assert base64.b64decode(packed).decode('utf-8') == original


def test_collate_appended_for_valid_collation_name():
    out = sql_build_value('v', collate='utf8mb4_bin')
    assert out == "'v' COLLATE utf8mb4_bin"
    long_out = sql_build_value('y' * 61, collate='utf8mb4_bin')
    assert 'CONVERT(FROM_BASE64(' in long_out
    assert long_out.endswith('COLLATE utf8mb4_bin')


def test_invalid_collation_name_never_reaches_the_sql():
    """Имя сличения — идентификатор: с мусором вместо него `COLLATE` не появляется вовсе."""
    assert 'COLLATE' not in sql_build_value('v', collate='bin; DROP TABLE t')
    assert 'COLLATE' not in sql_build_value('v', collate='bad name')
    assert 'COLLATE' not in sql_build_value('y' * 61, collate='')


# ————— UPDATE —————

def test_update_makes_exactly_one_assignment_per_statement():
    """По одному присваиванию на команду: ошибка в длинном значении стоит поля, не строки."""
    lines = sql_build_update('agents', {'note': 'ok', 'cnt': 3}, {'id': 7})
    assert len(lines) == 2
    for line in lines:
        set_part = line.split(' WHERE ')[0]
        assert set_part.count('=') == 1, line
        assert line.startswith('UPDATE `agents` SET `')
        assert line.endswith(' WHERE `id` = 7;')


def test_update_without_where_refused():
    """`UPDATE` без условия правит всю таблицу — отказ, а не молчаливый запрос."""
    with pytest.raises(ValueError):
        sql_build_update('t', {'a': 1}, {})


@pytest.mark.parametrize('bad_name', ['t; DROP', 't x', 'a`b', '', 'таблица'])
def test_update_refuses_unsafe_names(bad_name):
    """Идентификатор подстановкой не передаётся — единственная защита на входе."""
    with pytest.raises(ValueError):
        sql_build_update(bad_name, {'a': 1}, {'id': 1})
    with pytest.raises(ValueError):
        sql_build_update('t', {bad_name: 1}, {'id': 1})


def test_update_collate_lands_in_where_not_in_set():
    """`COLLATE` нужен сравнениям в `WHERE`; в записи он лишний и вредный."""
    [line] = sql_build_update('t', {'a': 'x' * 70}, {'id': 5, 'k': 'v'},
                              collate='utf8mb4_bin')
    set_part, where_part = line.split(' WHERE ')
    assert 'COLLATE' not in set_part
    assert where_part == "`id` = 5 AND `k` = 'v' COLLATE utf8mb4_bin;"


def test_update_none_value_writes_null():
    [line] = sql_build_update('t', {'a': None}, {'id': 1})
    assert line == 'UPDATE `t` SET `a` = NULL WHERE `id` = 1;'


# ————— INSERT —————

def test_insert_makes_one_statement_per_row():
    """Одна команда на строку: ошибка в одной записи не отменяет остальные."""
    lines = sql_build_insert('t', [{'a': 1, 'b': None}, {'a': 2, 'b': 'y'}])
    assert len(lines) == 2
    assert lines[0] == 'INSERT INTO `t` (`a`, `b`) VALUES (1, NULL);'
    assert lines[1] == 'INSERT INTO `t` (`a`, `b`) VALUES (2, \'y\');'


def test_insert_ignore_switches_the_verb():
    lines = sql_build_insert('t', [{'a': 1}], ignore=True)
    assert lines == ['INSERT IGNORE INTO `t` (`a`) VALUES (1);']


def test_insert_skips_empty_rows_and_missing_list():
    assert sql_build_insert('t', []) == []
    assert sql_build_insert('t', [{}]) == []
    assert sql_build_insert('t', [{'a': 1}, {}]) == \
        ['INSERT INTO `t` (`a`) VALUES (1);']
    assert sql_build_insert('t', None) == []


def test_insert_refuses_unsafe_column_name():
    with pytest.raises(ValueError):
        sql_build_insert('t', [{'a b': 1}])


def test_insert_long_value_goes_base64_inside_values():
    [line] = sql_build_insert('t', [{'blob': 'з' * 100}])
    assert 'CONVERT(FROM_BASE64(' in line and line.endswith('USING utf8mb4));')


# ————— CLI —————

def _cli(*args):
    return subprocess.run([sys.executable, '-m', 'sql_.sql_build', *args],
                          cwd=REPO, capture_output=True, text=True, timeout=30)


def test_cli_insert_prints_one_line_per_row():
    res = _cli('insert', 'agents', '--values', json.dumps([{'a': 1}, {'b': None}]))
    assert res.returncode == 0, res.stderr
    lines = res.stdout.strip().splitlines()
    assert len(lines) == 2
    assert all(line.startswith('INSERT INTO `agents`') for line in lines)


def test_cli_update_without_where_fails_loudly():
    res = _cli('update', 'agents', '--values', '{"a": 1}')
    assert res.returncode != 0
    assert 'where' in (res.stderr + res.stdout).lower()
